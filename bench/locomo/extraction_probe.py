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

ALIAS_DEFINITION_RULE = (
    "- aliases: other names in the text that refer to the exact same real-world object (full name, abbreviation, nickname). "
    "Names an entity uses to address or refer to someone else are NOT aliases of that entity; use [] when no explicit alias is stated.\n"
)
# Preserve the pre-definition prompt for comparisons against existing extraction caches.
BASELINE_EXTRACT = EXTRACT.replace(ALIAS_DEFINITION_RULE, "", 1)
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
ENTITY_OWNERSHIP_RULE = (
    "实体识别步骤：先识别原文中各个独立实体及其每次出现时所指的对象，"
    "再给同一对象分配唯一局部 ID，并填写 entities，最后以这些 ID 抽取 facts 和 events。\n"
    "entities.name 是该对象在原文中的主要名称；aliases 是同一个对象的其他实际名称，"
    "包括原文有证据的全称、简称、昵称或身份编号。只在确认两个名称指向同一对象时添加。"
    "aliases 不是该实体说过、提到或认识的其他对象的名称。"
    "只使用原文实际出现的名称，指代不明确时保留独立对象或留空 aliases。\n"
    "判断名称的指代时，区分动作主体、发言者、被称呼者、被提及者、组织及其成员。"
    "例如：‘Robert，又名 Bob’中 Bob 指向 Robert；"
    "‘Alice: Hi, Bob!’中 Alice 是发言者，Bob 是另一个对象，Alice 的 aliases 为 []；"
    "‘星河科技（简称星河）聘用了赵明’中星河是星河科技的别名，赵明是另一个对象；"
    "两家公司的员工分别叫张伟时，两个张伟各有独立 ID。"
    "输出前逐项核对每个别名与所属实体是否确指同一对象，删除指向其他对象或无法确认的别名。\n"
)
ENTITY_OWNERSHIP_PROMPT = BASELINE_EXTRACT.replace(
    "Output a single JSON object", ENTITY_OWNERSHIP_RULE + "Output a single JSON object", 1
)
ALIAS_EVIDENCE_RULE = (
    "\n对每个实体，先输出 alias_evidence 数组，再输出 aliases。"
    'alias_evidence 每项为 {"alias":"原文中的另一个名称","quote":"原文连续引文",'
    '"referent":"引文中该名称指向的实际对象及判断依据"}。'
    "引文需包含该别名；可以跨越连续多句。核对别名指向该实体自身的依据，"
    "仅当原文能建立两个名称的同一指称时，才同时写入 alias_evidence 和 aliases。"
    "实体出现的周边文本、发言中叫到其他人、两个名称同时出现，均不构成同一指称的依据。"
    "没有足够的依据时，两个数组均留空。不要因为别名存疑而遗漏该实体或其事实、事件。"
)
ALIAS_EVIDENCE_PROMPT = ENTITY_OWNERSHIP_PROMPT.replace(
    "Reuse the same local ID", "Reuse the same local ID" + ALIAS_EVIDENCE_RULE + "\n", 1
)
ALIAS_LINK_RULE = (
    "先识别原文中独立的实体，为每个实际对象分配局部 ID。"
    "再识别明确指向这些对象的其他名称（全称、简称、昵称、身份编号），"
    "在 alias_assignments 中记录每个名称实际指向的 entity_id 和含有该名称的原文 quote。"
    "entity_id 必须是所指对象的 ID，即该名称指向谁，而不是提到或说出该名称的人的 ID。"
    "例如‘李华：小周你好！’中的小周指被称呼者；‘周敏，又称小周’中的小周指周敏。"
    "原文无法确定名称的具体所指时不建立别名关系；同名的不同对象仍分配不同 ID。"
    "entities 中不要填写 aliases，所有别名统一输出在 alias_assignments 数组。\n"
)
ALIAS_LINK_PROMPT = (
    BASELINE_EXTRACT.replace("Output a single JSON object", ALIAS_LINK_RULE + "Output a single JSON object", 1)
    .replace(',"aliases":[]', "")
    .replace(
        '"facts":',
        '"alias_assignments":[{"entity_id":"a","alias":"Al","quote":"Alice (also known as Al)"}],\n'
        '"facts":',
        1,
    )
)
ALIAS_DEFINITION_PROMPT = BASELINE_EXTRACT.replace(
    "Rules:\n", "Rules:\n" + ALIAS_DEFINITION_RULE, 1
)
DIALOGUE_FORMAT_RULE = (
    "当前语料是对话记录。每条记录的格式为 [时间] Speaker 编号 (姓名): 发言内容。"
    "冒号左侧标记实际说话者，右侧是这个人说的话。每个 Speaker 行是一轮独立发言。\n"
)
DIALOGUE_FORMAT_PROMPT = ALIAS_DEFINITION_PROMPT.replace(
    "Output a single JSON object", DIALOGUE_FORMAT_RULE + "Output a single JSON object", 1
)
PROFILES = {
    "alias": BASELINE_EXTRACT + ALIAS_RULE,
    "language": BASELINE_EXTRACT + LANGUAGE_RULE,
    "both": BASELINE_EXTRACT + ALIAS_RULE + LANGUAGE_RULE,
    "entity-ownership": ENTITY_OWNERSHIP_PROMPT,
    "alias-evidence": ALIAS_EVIDENCE_PROMPT,
    "alias-links": ALIAS_LINK_PROMPT,
    "alias-definition": ALIAS_DEFINITION_PROMPT,
    "dialogue-format": DIALOGUE_FORMAT_PROMPT,
}
CJK = re.compile(r"[\u3400-\u9fff]")


class ExtractionProfileModel(CappedModel):
    """The standard meter receives the original stage; only extraction payload changes."""

    def __init__(self, args, prompt):
        super().__init__(args)
        self.prompt = prompt

    def prepare_payload(self, messages, tools):
        if messages and messages[0]["content"] == EXTRACT:
            messages = [{**messages[0], "content": self.prompt}, *messages[1:]]
        return super().prepare_payload(messages, tools)


class AliasLinkWriter(Writer):
    """Translate explicit local-ID assignments into the existing entity shape."""

    def ask(self, system, text):
        data = super().ask(system, text)
        if system != EXTRACT:
            return data
        entities = {item["id"]: item for item in data["entities"]}
        for item in entities.values():
            item["aliases"] = []
        for link in data.get("alias_assignments", []):
            if not isinstance(link, dict):
                continue
            entity_id, alias, quote = (link.get(key) for key in ("entity_id", "alias", "quote"))
            if not all(isinstance(value, str) and value for value in (entity_id, alias, quote)):
                continue
            if entity_id not in entities or quote not in text or alias not in quote:
                continue
            item = entities[entity_id]
            if alias != item["name"] and alias not in item["aliases"]:
                item["aliases"].append(alias)
        return data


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
                proof = (
                    {
                        entry.get("alias", "").casefold(): entry
                        for entry in item.get("alias_evidence", [])
                        if isinstance(entry, dict) and isinstance(entry.get("alias"), str)
                    }
                    if isinstance(item.get("alias_evidence"), list)
                    else {}
                )
                counts["participant_entities"] += owner in labels
                for alias in item.get("aliases", []):
                    counts["aliases"] += 1
                    counts["aliases_cjk"] += bool(CJK.search(alias))
                    folded = alias.casefold()
                    if "alias_evidence" in item:
                        counts["aliases_requiring_evidence"] += 1
                        entry = proof.get(folded, {})
                        quote = entry.get("quote")
                        counts["aliases_with_literal_evidence"] += bool(
                            isinstance(quote, str)
                            and quote in part
                            and folded in quote.casefold()
                            and entry.get("referent")
                        )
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
    parser.add_argument(
        "--profiles", nargs="+", choices=PROFILES, default=["alias", "language", "both"]
    )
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
    recorded_baseline_prompt = baseline_config.get("extract_prompt")
    if recorded_baseline_prompt is not None and recorded_baseline_prompt != BASELINE_EXTRACT:
        raise ValueError(
            "Baseline cache extract_prompt differs from current BASELINE_EXTRACT; "
            "run a fresh baseline extraction to avoid mixing prompt versions."
        )
    config = dict(
        baseline=str(args.baseline.resolve()),
        data=baseline_config["data_sha"],
        sample=args.sample,
        chunk=baseline_config["chunk"],
        model=baseline_config["model"],
        base_url=baseline_config["base_url"],
        window=baseline_config["window"],
        source_cache=hashes,
        prompts={k: PROFILES[k] for k in args.profiles},
        baseline_prompt=recorded_baseline_prompt,
        baseline_prompt_verified=recorded_baseline_prompt is not None,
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
        writer_type = AliasLinkWriter if name == "alias-links" else Writer
        writer = writer_type(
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
