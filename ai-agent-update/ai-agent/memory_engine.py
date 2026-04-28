import hashlib
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class MemoryChunk:
    file: str
    content: str
    score: float
    backend: str
    chunk_id: str


def tokenize(text: str) -> set[str]:
    return set(re.findall(r"[a-zA-Zа-яА-Я0-9_]+", text.lower()))


def make_chunk_id(file_name: str, content: str) -> str:
    digest = hashlib.sha256(f"{file_name}:{content}".encode("utf-8")).hexdigest()
    return digest[:12]


def list_markdown_files(memory_dir: Path) -> list[Path]:
    return sorted(memory_dir.glob("*.md"))


def load_keyword_chunks(memory_dir: Path) -> list[MemoryChunk]:
    chunks: list[MemoryChunk] = []
    for path in list_markdown_files(memory_dir):
        content = path.read_text(encoding="utf-8").strip()
        if not content:
            continue
        chunks.append(
            MemoryChunk(
                file=path.name,
                content=content,
                score=0,
                backend="keyword",
                chunk_id=make_chunk_id(path.name, content),
            )
        )
    return chunks


def load_llamaindex_chunks(memory_dir: Path) -> list[MemoryChunk]:
    warnings.filterwarnings(
        "ignore",
        message=".*validate_default.*",
        category=Warning,
    )
    try:
        from llama_index.core import SimpleDirectoryReader
    except ImportError as exc:
        raise RuntimeError("LlamaIndex не установлен.") from exc

    reader = SimpleDirectoryReader(
        input_dir=str(memory_dir),
        required_exts=[".md"],
        recursive=False,
    )
    documents = reader.load_data()

    chunks: list[MemoryChunk] = []
    for document in documents:
        file_name = Path(str(document.metadata.get("file_name", "memory.md"))).name
        for content in split_markdown_text(document.get_content()):
            chunks.append(
                MemoryChunk(
                    file=file_name,
                    content=content,
                    score=0,
                    backend="llamaindex",
                    chunk_id=make_chunk_id(file_name, content),
                )
            )
    return chunks


def split_markdown_text(text: str, max_chars: int = 1200) -> list[str]:
    sections = re.split(r"(?=^#{1,3}\s+)", text.strip(), flags=re.MULTILINE)
    chunks: list[str] = []

    for section in sections:
        cleaned = section.strip()
        if not cleaned:
            continue
        if len(cleaned) <= max_chars:
            chunks.append(cleaned)
            continue

        paragraphs = [paragraph.strip() for paragraph in cleaned.split("\n\n") if paragraph.strip()]
        current = ""
        for paragraph in paragraphs:
            candidate = f"{current}\n\n{paragraph}".strip()
            if len(candidate) <= max_chars:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = paragraph
        if current:
            chunks.append(current)

    return chunks


def score_chunks(query: str, chunks: list[MemoryChunk]) -> list[MemoryChunk]:
    query_tokens = tokenize(query)
    scored = []

    for chunk in chunks:
        chunk_tokens = tokenize(chunk.content)
        overlap = len(query_tokens & chunk_tokens)
        density = overlap / max(len(query_tokens), 1)
        score = round(overlap + density, 4)
        scored.append(
            MemoryChunk(
                file=chunk.file,
                content=chunk.content,
                score=score,
                backend=chunk.backend,
                chunk_id=chunk.chunk_id,
            )
        )

    return sorted(scored, key=lambda item: item.score, reverse=True)


def retrieve_memory(
    query: str,
    memory_dir: Path,
    *,
    top_k: int = 3,
    backend: str = "llamaindex",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    selected_backend = backend
    fallback_reason = None

    try:
        if backend == "llamaindex":
            chunks = load_llamaindex_chunks(memory_dir)
        elif backend == "keyword":
            chunks = load_keyword_chunks(memory_dir)
        else:
            raise RuntimeError(f"Неизвестный memory backend: {backend}")
    except Exception as exc:
        selected_backend = "keyword"
        fallback_reason = str(exc)
        chunks = load_keyword_chunks(memory_dir)

    ranked = score_chunks(query, chunks)
    selected = [chunk for chunk in ranked if chunk.score > 0][:top_k]
    if not selected:
        selected = ranked[:1]

    result = [
        {
            "file": chunk.file,
            "score": chunk.score,
            "content": chunk.content,
            "backend": chunk.backend,
            "chunk_id": chunk.chunk_id,
        }
        for chunk in selected
    ]
    metadata = {
        "requested_backend": backend,
        "used_backend": selected_backend,
        "fallback_reason": fallback_reason,
        "chunks_total": len(chunks),
        "chunks_selected": len(result),
    }
    return result, metadata
