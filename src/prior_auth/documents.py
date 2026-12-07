import hashlib
import logging
from pathlib import Path

from pydantic import BaseModel
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from prior_auth.models import Document

logger = logging.getLogger(__name__)


class CaseDocuments(BaseModel):
    documents: list[Document]
    unreadable: dict[str, str]  # file name -> why it could not be used
    fingerprint: str  # sha256 of the files, so a run can be traced to its exact inputs


def load_case_documents(case_dir: Path) -> CaseDocuments:
    """Read every PDF in a case folder.

    A broken or image-only file is recorded as unreadable instead of failing the run,
    so the decision step can send the case to manual review with a clear reason.
    """
    if not case_dir.is_dir():
        raise FileNotFoundError(f"Case folder not found: {case_dir}")

    documents: list[Document] = []
    unreadable: dict[str, str] = {}
    digest = hashlib.sha256()

    for path in sorted(case_dir.glob("*.pdf")):
        digest.update(path.read_bytes())
        try:
            pages = [page.extract_text() or "" for page in PdfReader(path).pages]
        except (PdfReadError, OSError) as error:
            logger.warning("Could not read %s: %s", path.name, error)
            unreadable[path.name] = f"could not be read ({error})"
            continue

        if not any(page.strip() for page in pages):
            unreadable[path.name] = "has no text layer (scanned image?)"
            continue

        documents.append(Document(file_name=path.name, pages=pages))

    logger.info("Loaded %d documents from %s", len(documents), case_dir)
    return CaseDocuments(documents=documents, unreadable=unreadable, fingerprint=digest.hexdigest())
