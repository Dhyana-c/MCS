"""Bounded, exhaustive candidate comparisons shared by both ingest drivers."""

from __future__ import annotations

from collections import defaultdict

from .request_budget import TooLarge


def pack_groups(groups):
    request = []
    allow = {}
    for group in groups:
        local = {f"k{i}": key for i, key in enumerate(group["candidates"])}
        allow[group["id"]] = local
        request.append(
            {
                **group,
                "candidates": {token: group["candidates"][key] for token, key in local.items()},
            }
        )
    return request, allow


def candidate_rounds(groups, fits=None, *, page_size=8, batch_size=8):
    """Yield bounded comparison batches; every recalled candidate is compared.

    The caller sends back group-id -> actual candidate-id nominations.
    When more than one page nominates a candidate, compare the nominees
    in another round. An unresolved comparison must never silently discard
    the unexamined tail or choose arbitrarily.
    """
    if page_size < 2 or batch_size < 1:
        raise ValueError("Invalid resolution page or batch size")
    fits = fits or (lambda _batch: True)
    pending = [group for group in groups if group["candidates"]]
    selected = {}
    while pending:
        pages = []
        for group in pending:
            page = {}
            for key, value in group["candidates"].items():
                next_page = {**page, key: value}
                if page and (
                    len(next_page) > page_size or not fits([{**group, "candidates": next_page}])
                ):
                    pages.append({**group, "candidates": page})
                    page = {}
                page[key] = value
                if not fits([{**group, "candidates": page}]):
                    raise TooLarge("A complete resolution candidate cannot fit the request budget")
            if page:
                pages.append({**group, "candidates": page})

        nominees = defaultdict(list)
        batch = []
        ids = set()
        for page in pages:
            identity = page["id"]
            if batch and (identity in ids or len(batch) >= batch_size or not fits([*batch, page])):
                matches = yield batch
                for item in batch:
                    choice = matches.get(item["id"])
                    if choice in item["candidates"]:
                        nominees[item["id"]].append(choice)
                batch, ids = [], set()
            batch.append(page)
            ids.add(identity)
        if batch:
            matches = yield batch
            for item in batch:
                choice = matches.get(item["id"])
                if choice in item["candidates"]:
                    nominees[item["id"]].append(choice)

        next_round = []
        for group in pending:
            key = group["id"]
            winners = list(dict.fromkeys(nominees[key]))
            if not winners:
                continue
            if len(winners) == 1:
                selected[key] = winners[0]
                continue
            if len(winners) >= len(group["candidates"]):
                raise TooLarge("Final resolution candidates cannot fit a joint comparison")
            next_round.append(
                {
                    **group,
                    "candidates": {
                        candidate: group["candidates"][candidate] for candidate in winners
                    },
                }
            )
        pending = next_round
    return selected
