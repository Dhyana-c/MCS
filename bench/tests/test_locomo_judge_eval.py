"""End-to-end offline tests of the saved-answer LoCoMo judge."""

import hashlib
import json
import sys
from types import SimpleNamespace

import pytest

from bench.locomo import eval_existing_graph, full_context_eval, native_eval
from bench.locomo import judge_eval as judge
from mcs.core.checkpoint import read, write


@pytest.fixture
def case(tmp_path, monkeypatch):
    data = tmp_path / "data.json"
    qa = [
        dict(category=4, question="Who?", answer="Ada"),
        dict(category=2, question="When?", answer="Monday"),
    ]
    write(data, [dict(sample_id="sample", qa=qa)])
    folder = tmp_path / "results"
    folder.mkdir()
    run = tmp_path / "qa"
    run.mkdir()
    write(
        run / "config.json",
        dict(
            sample="sample",
            ids=[0, 1],
            model="reader",
            code="a",
            data_sha=hashlib.sha256(data.read_bytes()).hexdigest(),
        ),
    )
    for i, q in enumerate(qa):
        write(
            run / f"q-{i}.json",
            dict(
                id=i,
                question=q["question"],
                category=q["category"],
                raw_reply=q["answer"],
                reply="Unknown",
                score=0,
            ),
        )
    args = SimpleNamespace(
        folder=folder,
        run=[f"test={run}"],
        data=data,
        sample="sample",
        model="grader",
        base_url="mock",
        temperature=0,
        cap=50000,
        workers=1,
        seed=42,
        field="raw_reply",
        judge_template=None,
        require_independent=True,
        all_non_adversarial=False,
        allow_mixed_code=False,
        validate_only=False,
    )
    model = SimpleNamespace(
        counts={},
        chat=lambda *_: SimpleNamespace(
            content='{"verdict":"CORRECT","correct":1,"reason":"matches"}'
        ),
    )
    monkeypatch.setattr(judge, "CappedModel", lambda _: model)
    return args, run, model


@pytest.mark.parametrize(
    "issue",
    [
        "missing",
        "extra",
        "duplicate_label",
        "sample",
        "data_sha",
        "duplicate_id",
        "id",
        "category",
        "question",
        "raw_reply",
        "empty",
        "same_model",
        "subset",
        "mixed_code",
    ],
)
def test_rejects_unpaired_or_unverifiable_answers_before_grading(case, issue):
    import shutil

    args, path, _ = case
    config = read(path / "config.json")
    row = read(path / "q-0.json")
    if issue == "missing":
        (path / "q-1.json").unlink()
    elif issue == "extra":
        write(path / "q-2.json", row)
    elif issue == "duplicate_label":
        args.run *= 2
    elif issue in ("sample", "data_sha"):
        config[issue] = "other"
    elif issue == "duplicate_id":
        config["ids"] = [0, 1, 1]
    elif issue == "same_model":
        args.model = "reader"
    elif issue == "mixed_code":
        other = path.with_name("other")
        shutil.copytree(path, other)
        write(other / "config.json", dict(config, code="b"))
        args.run.append(f"other={other}")
    elif issue == "subset":
        args.all_non_adversarial = True
        config["ids"] = [0]
        (path / "q-1.json").unlink()
    elif issue == "empty":
        row["raw_reply"] = " "
    elif issue == "raw_reply":
        del row["raw_reply"]
    else:
        row[issue] = "mismatch"
    write(path / "config.json", config)
    write(path / "q-0.json", row)
    with pytest.raises(ValueError):
        judge.run(args)
    assert not (args.folder / "report.json").exists()


def test_incomplete_never_publishes_and_resume_reuses_only_completed_results(case):
    args, path, model = case
    success = model.chat

    def failing(messages, tools):
        if json.loads(messages[-1]["content"])["candidate_answer"] == "Monday":
            raise TimeoutError()
        return success()

    model.chat = failing
    with pytest.raises(RuntimeError, match="incomplete"):
        judge.run(args)
    assert not (args.folder / "report.json").exists()
    assert read(args.folder / "progress.json")["completed"] == 1

    def recover(messages, tools):
        assert json.loads(messages[-1]["content"])["candidate_answer"] == "Monday"
        return SimpleNamespace(content='{"verdict":"WRONG","correct":0,"reason":"wrong"}')

    model.chat = recover
    judge.run(args)
    report = read(args.folder / "report.json")
    result = report["summary"]["test"]
    assert (result["n"], result["accuracy"], result["non_adv_accuracy"]) == (2, 0.5, 0.5)
    assert result["official_f1"] == 1
    assert json.loads(report["per_question"]["0"]["verdicts"]["test"]["raw"])["correct"] == 1
    write(path / "q-0.json", dict(read(path / "q-0.json"), raw_reply="Changed"))
    with pytest.raises(ValueError):
        judge.run(args)


def test_external_label_protocol_uses_only_the_selected_answer_and_is_frozen(case):
    args, path, model = case
    args.field = "reply"
    args.judge_template = path / "template.json"
    write(
        args.judge_template,
        dict(system="Grade", user="{question}|{gold_answer}|{candidate_answer}"),
    )

    def grade(messages, tools):
        assert messages[-1]["content"] in {"Who?|Ada|Unknown", "When?|Monday|Unknown"}
        return SimpleNamespace(content='{"label":"WRONG"}')

    model.chat = grade
    judge.run(args)
    report = read(args.folder / "report.json")
    assert report["summary"]["test"]["accuracy"] == 0
    assert report["summary"]["test"]["official_f1"] == 0
    assert report["config"]["protocol"] == "external-label"
    write(args.judge_template, dict(read(args.judge_template), system="Changed"))
    with pytest.raises(ValueError):
        judge.run(args)


@pytest.mark.parametrize(
    "raw",
    [
        '{"verdict":"CORRECT","correct":0,"reason":"contradictory"}',
        '{"verdict":"CORRECT","correct":1}',
        '{"verdict":"CORRECT","correct":1,"reason":"  "}',
        '{"verdict":"WRONG","verdict":"CORRECT","correct":1,"reason":"x"}',
    ],
)
def test_inconsistent_or_unexplained_verdict_is_not_a_valid_grade(raw):
    with pytest.raises(ValueError):
        judge.parse_verdict(raw)


@pytest.mark.parametrize(
    "module, entry, extra",
    [
        (native_eval, "evaluate", []),
        (eval_existing_graph, "evaluate", ["--source-db", "sample.db"]),
        (full_context_eval, "run", []),
    ],
)
def test_answer_rewriting_requires_explicit_opt_in(module, entry, extra, tmp_path, monkeypatch):
    parsed = []
    monkeypatch.setenv("MCS_API_KEY", "offline")
    monkeypatch.setattr(module, entry, parsed.append)
    for flags in ([], ["--answer-format", "postprocess"]):
        monkeypatch.setattr(sys, "argv", ["test", str(tmp_path), "--sample", "x", *extra, *flags])
        module.main()
        assert parsed[-1].answer_format == ("postprocess" if flags else "default")


def test_whole_dataset_preflight_and_question_weighted_accuracy(case):
    args, folder, model = case
    args.all_conversations = True
    args.require_independent = True
    source = read(args.data)[0]
    other = dict(
        sample_id="second",
        qa=[
            dict(category=5, question="Trap?", adversarial_answer="red"),
            dict(category=4, question="Where?", answer="Home"),
        ],
    )
    write(args.data, [source, other])
    first = folder.rename(folder.with_name("sample"))
    args.run = [f"test={first.parent}"]
    config = dict(
        read(first / "config.json"), data_sha=hashlib.sha256(args.data.read_bytes()).hexdigest()
    )
    write(first / "config.json", config)
    second = first.with_name("second")
    second.mkdir()
    write(second / "config.json", dict(config, sample="second", ids=[1]))
    with pytest.raises(ValueError):
        judge.run(args)
    assert not (args.folder / "config.json").exists()
    write(second / "q-1.json", dict(id=1, category=4, question="Where?", raw_reply="Away"))

    def grade(messages, tools):
        answer = json.loads(messages[-1]["content"])["candidate_answer"]
        return SimpleNamespace(
            content=json.dumps(
                dict(
                    verdict="WRONG" if answer == "Away" else "CORRECT",
                    correct=int(answer != "Away"),
                    reason="graded",
                )
            )
        )

    model.chat = grade
    judge.run(args)
    report = read(args.folder / "report.json")
    assert report["summary"]["test"]["accuracy"] == 2 / 3
    assert report["summary"]["test"]["non_adv_n"] == 3
    assert set(report["per_question"]) == {"sample/0", "sample/1", "second/1"}


def test_filter_preserves_original_non_consecutive_ids():
    data = dict(qa=[dict(category=i) for i in (5, 1, 5, 4)])
    rows = native_eval.select_questions(data, None, 1, exclude_adversarial=True)
    assert [i for i, _ in rows] == [1, 3]
    rows = native_eval.select_questions(data, None, 1, only_adversarial=True)
    assert [i for i, _ in rows] == [0, 2]
    with pytest.raises(ValueError):
        native_eval.select_questions(data, None, 1, exclude_adversarial=True, only_adversarial=True)
    with pytest.raises(ValueError):
        native_eval.select_questions(data, 0, 1)


@pytest.mark.parametrize("term", ["error", "budget", "truncated", "shutting_down"])
def test_rejects_non_answer_termination(case, term):
    args, path, _ = case
    write(path / "q-0.json", dict(read(path / "q-0.json"), termination=term))
    with pytest.raises(ValueError):
        judge.run(args)
