"""One way to say what is inside a folder, for the copy and for the restore alike."""

from hashlib import sha256
from pathlib import Path


def checksums(folder: Path) -> dict[str, str]:
    """Relative path -> SHA-256 of every file below `folder`."""
    result = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and not path.is_symlink():
            digest = sha256()
            with path.open("rb") as file:
                while block := file.read(1 << 20):
                    digest.update(block)
            result[path.relative_to(folder).as_posix()] = digest.hexdigest()
    return result
