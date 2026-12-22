"""Extraction-only A/B tests for generic alias and language prompt constraints."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

from bench.locomo.native_eval import DEFAULT_DATA, sessions
from bench.multihop_rag.full_eval import CappedModel
from bench.multihop_rag.official_probe import code_fingerprint, run_lock
from mcs import RequestBudget
from mcs.core.bulk import extract
from mcs.core.checkpoint import read, write
from mcs.core.ingest import EXTRACT, Writer, validate

ALIAS_RULE = (
    "\n别名语义约束：aliases 中的每一项必须是原文明确用于指称该实体自身的别名、简称、"
    "昵称或身份编号。区分说话者、被称呼者和发言中提到的第三人。"
    "一句话中对他人的称呼属于被称呼者，绝不能当作说话者自己的别名。"
    "仅在同一实体指称明确且该称呼可在原文逐字找到时才填入 aliases。"
    "禁止凭相似姓名、同句出现或猜测建立别名。证据不明确就填 []，不因此省略实体、事实或事件。"
)
LANGUAGE_RULE = (
    "\n语言一致性：entities.name、entities.description、entities.aliases、facts.text、"
    "events.text、events.anchor（存在时）均使用对应原文的语言，"
    "英文语料写英文、中文语料写中文；混合语言按对应引用片段的语言表达。"
    "不要因为指令或 JSON 示例使用中文就把其他语言译成中文。"
    "专有名词、编号和逐字引文保持原样，时间原文不翻译；结构字段名与 JSON 格式无需变化。"
)
PROFILES = {"alias": ALIAS_RULE, "language": LANGUAGE_RULE, "both": ALIAS_RULE + LANGUAGE_RULE}
CJK = re.compile(r"[\u3400-\u9fff]")


class ExtractionProfileModel(CappedModel):
    """The standard meter receives the original stage; only extraction payload changes."""

    def __init__(self, args, addendum):
        super().__init__(args)
        self.addendum = addendum

    def prepare_payload(self, messages, tools):
        if messages and messages[0]["content"] == EXTRACT:
            messages = [{**messages[0], "content": EXTRACT + self.addendum}, *messages[1:]]
        return super().prepare_payload(messages, tools)


def cache_name(text):
    return hashlib.sha256(text.encode()).hexdigest() + ".json"


def alias_map(conversation, extras):
    """Gold-free diagnostic labels sourced from participant metadata and a reviewer's spellings."""
    names = [conversation["speaker_a"], conversation["speaker_b"]]
    labels = {n.casefold(): {n.casefold(), f"p{i + 1}"} for i, n in enumerate(names)}
    for spec in extras:
        name, aliases = spec.split("=", 1)
        if name.casefold() not in labels:
            raise ValueError(f"Unknown diagnostic participant {name}")
        labels[name.casefold()].update(
            a.strip().casefold() for a in aliases.split(",") if a.strip()
        )
    return labels


def diagnostics(parts, cache_dir, labels):
    counts = Counter()
    problems = []
    for part in parts:
        name = cache_name(part)
        data = read(cache_dir / name)
        validate(part, data)
        counts["chunks"] += 1
        counts["rejected"] += len(data.get("rejected", []))
        counts["rejected_chunks"] += bool(data.get("rejected"))
        for section in ("entities", "facts", "events"):
            counts[section] += len(data[section])
            for item in data[section]:
                fields = (
                    ("name", "description")
                    if section == "entities"
                    else ("text", "anchor")
                    if section == "events"
                    else ("text",)
                )
                for field in fields:
                    value = item.get(field)
                    if isinstance(value, str) and value:
                        key = f"{section}_{field}"
                        counts[key] += 1
                        counts[key + "_cjk"] += bool(CJK.search(value))
                if section != "entities":
                    continue
                owner = item["name"].casefold()
                counts["participant_entities"] += owner in labels
                for alias in item.get("aliases", []):
                    counts["aliases"] += 1
                    counts["aliases_cjk"] += bool(CJK.search(alias))
                    folded = alias.casefold()
                    absent = folded not in part.casefold()
                    counts["aliases_absent"] += absent
                    clash = owner in labels and any(
                        folded in other
                        for other_owner, other in labels.items()
                        if other_owner != owner
                    )
                    counts["participant_aliases"] += owner in labels
                    counts["participant_alias_conflicts"] += clash
                    counts["participant_alias_known"] += owner in labels and folded in labels[owner]
                    if absent or clash:
                        problems.append(
                            dict(
                                chunk=name,
                                entity=item["name"],
                                alias=alias,
                                quote=item["quote"],
                                absent=absent,
                                conflict=clash,
                            )
                        )
    return dict(counts), problems


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--sample", default="conv-26")
    parser.add_argument("--profiles", nargs="+", choices=PROFILES, default=list(PROFILES))
    parser.add_argument(
        "--known-alias", action="append", default=[], help="Diagnostic only (name=alias,alias)"
    )
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--cap-per-profile", type=int, default=2_000_000)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if not 1 <= args.workers <= 32 or len(set(args.profiles)) != len(args.profiles):
        parser.error("Invalid worker count or duplicate profile")
    args.folder.mkdir(parents=True, exist_ok=True)
    with run_lock(args.folder):
        evaluate(args)


def evaluate(args):
    baseline_config = read(args.baseline / "config.json")
    raw = args.data.read_bytes()
    record = next(d for d in json.loads(raw) if d["sample_id"] == args.sample)
    if (
        baseline_config["data_sha"] != hashlib.sha256(raw).hexdigest()
        or baseline_config["sample"] != args.sample
        or not baseline_config.get("speaker_identity")
    ):
        raise ValueError("Baseline must use the same data, conversation and speaker preprocessing")
    layouts = {}
    list(
        sessions(
            record, speaker_identity=True, chunk_chars=baseline_config["chunk"], layouts=layouts
        )
    )
    parts = [p for rows in layouts.values() for p in rows]
    labels = alias_map(record["conversation"], args.known_alias)
    base_cache = args.baseline / "build" / "cache"
    baseline_counts, baseline_problems = diagnostics(parts, base_cache, labels)
    hashes = {
        cache_name(p): hashlib.sha256((base_cache / cache_name(p)).read_bytes()).hexdigest()
        for p in parts
    }
    config = dict(
        baseline=str(args.baseline.resolve()),
        data=baseline_config["data_sha"],
        sample=args.sample,
        chunk=baseline_config["chunk"],
        model=baseline_config["model"],
        base_url=baseline_config["base_url"],
        window=baseline_config["window"],
        source_cache=hashes,
        prompts={k: EXTRACT + PROFILES[k] for k in args.profiles},
        baseline_prompt=EXTRACT,
        code=code_fingerprint(),
        runner=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        labels={k: sorted(v) for k, v in labels.items()},
    )
    config_path = args.folder / "config.json"
    if config_path.exists():
        if not args.resume or read(config_path) != config:
            raise ValueError("Resume requires identical experiment configuration")
    else:
        write(config_path, config)
    report = {
        "baseline": {
            "counts": baseline_counts,
            "problems": baseline_problems,
            "historical_extract_usage": {
                k: v
                for k, v in read(args.baseline / "build.json")["usage"].items()
                if k.startswith("extract_")
            },
        }
    }
    write(args.folder / "report.json", report)
    if not os.environ.get("MCS_API_KEY"):
        import getpass

        os.environ["MCS_API_KEY"] = getpass.getpass("MCS API key: ")

    for name in args.profiles:
        folder = args.folder / name
        cache = folder / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        model = ExtractionProfileModel(
            SimpleNamespace(
                model=config["model"],
                base_url=config["base_url"],
                folder=folder,
                cap=args.cap_per_profile,
                window=config["window"],
            ),
            PROFILES[name],
        )
        writer = Writer(
            None, None, model, RequestBudget(window=config["window"], strict=False, output=8192)
        )
        completed = sum((cache / cache_name(part)).exists() for part in parts)
        started = time.monotonic()

        def progress(profile, done, used):
            state = dict(profile=profile, completed=done, total=len(parts), charged=used)
            write(args.folder / "progress.json", state)
            print(state, flush=True)

        progress(name, completed, model.counts["charged"])
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [
                pool.submit(extract, writer, part, cache / cache_name(part))
                for part in parts
                if not (cache / cache_name(part)).exists()
            ]
            for future in as_completed(futures):
                future.result()
                completed += 1
                if completed % 10 == 0 or completed == len(parts):
                    progress(name, completed, model.counts["charged"])
        counts, problems = diagnostics(parts, cache, labels)
        report[name] = dict(
            counts=counts,
            problems=problems,
            usage=dict(model.counts),
            seconds=time.monotonic() - started,
        )
        write(args.folder / "report.json", report)
    write(args.folder / "progress.json", {"phase": "complete", "profiles": args.profiles})
    print("Extraction comparison completed", flush=True)


if __name__ == "__main__":
    main()
