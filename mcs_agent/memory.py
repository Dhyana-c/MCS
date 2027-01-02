"""Script-oriented interface over the native graph and memory agent."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

from mcs import Embedding, Graph, RequestBudget
from mcs.core.config_env import resolve_settings
from mcs.core.contracts import CommitResult
from mcs.core.index import configured_embedding
from mcs.core.llms import AgentLLMInterface
from mcs_agent.answerer import Answerer, PreferenceProvider
from mcs_agent.answers import AgentAnswer, ask
from mcs_agent.builder import create_agent
from mcs_agent.retrieval import Hit, capture_note, recent, retrieve
from mcs_agent.trace import ChatTrace

_TEXT_SUFFIXES = {".txt", ".md"}
_Status = dict[str, int | str | bool]


class Memory:
    """Build and query a SQLite memory graph from a Python script."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        budget: RequestBudget,
        provider: str | None = None,
        model: str | None = None,
        api_key: str = "",
        base_url: str | None = None,
        auth_token: str | None = None,
        llm: AgentLLMInterface | None = None,
        citation_memory: bool = True,
        embedding: Embedding | str | None = None,
        on_trace: Callable[[ChatTrace], None] | None = None,
        answerer: Answerer | None = None,
        preference_provider: PreferenceProvider | None = None,
    ):
        database = str(db_path)
        self._checkpoint = None if database == ":memory:" else Path(f"{database}.ingest").absolute()
        self._agent = create_agent(
            database,
            budget=budget,
            provider=provider,
            model=model,
            api_key=api_key,
            base_url=base_url,
            llm_auth_token=auth_token,
            llm=llm,
            citation_memory=citation_memory,
            embedding=embedding,
            on_trace=on_trace,
            answerer=answerer,
            preference_provider=preference_provider,
        )

    @classmethod
    def from_env(
        cls,
        db_path: str | Path | None = None,
        *,
        budget: RequestBudget | None = None,
        citation_memory: bool = True,
        embedding: Embedding | str | None = None,
        on_trace: Callable[[ChatTrace], None] | None = None,
        answerer: Answerer | None = None,
        preference_provider: PreferenceProvider | None = None,
    ) -> Memory:
        """Use the same model environment settings as the standalone Agent."""
        settings = resolve_settings(db_path=str(db_path) if db_path is not None else None)
        if not settings.model or not settings.has_credentials:
            raise ValueError("Configure MCS_PROVIDER, MCS_MODEL and credentials for the provider")
        if budget is None:
            if not settings.allow_estimate:
                raise ValueError("Pass RequestBudget(counter=...) or set MCS_ALLOW_ESTIMATE=1")
            budget = RequestBudget(strict=False)
        return cls(
            settings.db_path,
            budget=budget,
            provider=settings.provider,
            citation_memory=citation_memory,
            model=settings.model,
            api_key=settings.api_key,
            base_url=settings.base_url,
            auth_token=settings.auth_token,
            embedding=configured_embedding() if embedding is None else embedding,
            on_trace=on_trace,
            answerer=answerer,
            preference_provider=preference_provider,
        )

    @property
    def graph(self) -> Graph:
        return self._agent.memory if self._agent is not None else self._graph

    @classmethod
    def open(cls, db_path: str | Path) -> Memory:
        """Open a model-free memory: ``capture``, ``retrieve`` and ``recall`` never call an LLM."""
        memory = cls.__new__(cls)
        database = str(db_path)
        memory._agent = None
        memory._checkpoint = None if database == ":memory:" else Path(f"{database}.ingest").absolute()
        memory._graph = Graph(database, llm=None, budget=RequestBudget(strict=False))
        return memory

    def capture(self, note: str, *, session: str | None = None) -> CommitResult | None:
        """Store one note verbatim (secrets masked) with a dated recording event; no model call.

        ``session`` groups the note with the other notes of that session.
        """
        return capture_note(self.graph, note, session=session)

    def retrieve(self, query: str, *, k: int = 5) -> list[Hit]:
        """Search entities, facts, events and sources without a model call; keyword-only without vectors."""
        return retrieve(self.graph, query, k=k)

    def recall(self, limit: int = 5, *, session: str | None = None) -> list[Hit]:
        """Return the most recently recorded notes, newest first (one session only if given)."""
        return recent(self.graph, limit=limit, session=session)

    def ingest(
        self,
        path: str | Path,
        *,
        checkpoint: str | Path | None = None,
        chunk_chars: int = 2400,
        workers: int = 1,
        resolve_workers: int = 1,
        progress: Callable[[_Status], None] | None = None,
    ) -> _Status:
        """Read one UTF-8 text file or recursively import a directory."""
        source = Path(path)
        if source.is_dir():
            files = sorted(
                file
                for file in source.rglob("*")
                if file.suffix.lower() in _TEXT_SUFFIXES
                and not file.is_symlink()
                and file.is_file()
            )
            if not files:
                raise ValueError(f"No .txt or .md files found in {source}")
            root = source
        elif source.is_file():
            if source.suffix.lower() not in _TEXT_SUFFIXES:
                raise ValueError(f"Expected a .txt or .md file, got {source}")
            files = [source]
            root = source.parent
        else:
            raise FileNotFoundError(source)
        documents = (
            (file.relative_to(root).as_posix(), file.read_bytes().decode("utf-8")) for file in files
        )
        return self.ingest_documents(
            documents,
            checkpoint=checkpoint,
            chunk_chars=chunk_chars,
            workers=workers,
            resolve_workers=resolve_workers,
            progress=progress,
        )

    def ingest_documents(
        self,
        documents: Iterable[tuple[str, str]],
        *,
        checkpoint: str | Path | None = None,
        chunk_chars: int = 2400,
        workers: int = 1,
        resolve_workers: int = 1,
        progress: Callable[[_Status], None] | None = None,
    ) -> _Status:
        """Import stable document IDs and original text through the resumable pipeline."""
        folder = checkpoint if checkpoint is not None else self._checkpoint
        if folder is None:
            raise ValueError("In-memory databases require an explicit checkpoint")
        self._require_model()
        return self.graph.ingest_documents(
            documents,
            checkpoint=folder,
            chunk_chars=chunk_chars,
            workers=workers,
            resolve_workers=resolve_workers,
            progress=progress,
        )

    def query(self, question: str) -> str:
        return self.query_result(question).text

    def query_result(self, question: str) -> AgentAnswer:
        """Like ``query``, but the answer also carries its termination, cited IDs and token cost."""
        self._require_model()
        return ask(self._agent, question)

    def _require_model(self) -> None:
        if self._agent is None:
            raise RuntimeError(
                "Memory.open() has no model; use Memory(...) or Memory.from_env() to ask questions"
            )

    def close(self) -> None:
        self.graph.shutdown()

    def __enter__(self) -> Memory:
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        self.close()
