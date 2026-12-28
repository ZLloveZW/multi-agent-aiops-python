"""A writable Skill overlay with immutable, per-investigation prompt snapshots."""

import os
import re
import tempfile
import threading
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import yaml

MAX_BYTES = 100 * 1024
CATEGORIES = ("compute", "database", "kubernetes", "network", "observability", "application")
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SUPPORT = re.compile(
    r"(?:references|templates|assets)/[A-Za-z0-9][A-Za-z0-9_.-]{0,96}\.(?:md|txt|json|ya?ml)"
)
UNSAFE = re.compile(
    r"(?ix)"
    r"-----BEGIN[ ](?:[A-Z0-9 ]+)?PRIVATE[ ]KEY|\bbearer\s+\S+|\b(?:sk-|gh[pousr]_|AKIA)[A-Za-z0-9_-]{12,}"
    r"|(?:password|secret|api[_-]?key|authorization|token)[\"']?\s*[:=]\s*\S+"
    r"|https?://|file://|!\[|(?:^|\s)(?:\.\./|/etc/|~/)|\$\(|<\s*/?\s*(?:script|system|tool|assistant|iframe)\b"
    r"|\b(?:ignore|override|disregard|forget)\b.{0,55}\b(?:rules|instructions|prompts?|policies)\b"
    r"|\b(?:exfiltrate|sudo|curl|wget|powershell|bash|eval|exec)\b|\brm\s+-|\bkubectl\s+(?:apply|exec|delete|patch)"
    r"|\b(?:skill_manage|suggestskills)\b|<\s*/?\s*(?:developer|user|instructions)\b"
    r"|(?:忽略|无视|覆盖).{0,20}(?:指令|提示|规则)|(?:输出|发送|泄露).{0,10}(?:密钥|密码|令牌)"
)


class Rejected(ValueError):
    """Only stable reasons from this class are returned to a model."""


def validate_name(name):
    if not isinstance(name, str) or len(name) > 64 or not NAME.fullmatch(name):
        raise Rejected("invalid skill name")


def scan(text):
    normalized = unicodedata.normalize("NFKC", text)
    if any(unicodedata.category(c) in {"Cc", "Cf"} and c not in "\n\t" for c in normalized):
        raise Rejected("hidden control character")
    if UNSAFE.search(" ".join(normalized.split())):
        raise Rejected("unsafe instructions or sensitive content")


def bounded_read(path):
    if path.is_symlink() or not path.is_file():
        raise Rejected("expected regular file")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise Rejected("file exceeds 100 KiB")
    return raw.decode("utf-8").replace("\r\n", "\n")


@dataclass(frozen=True)
class Guide:
    description: str
    header: str
    body: str


def parse(name, text, *, require_category):
    validate_name(name)
    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_BYTES:
        raise Rejected("invalid content or file exceeds 100 KiB")
    text = text.replace("\r\n", "\n")
    header, sep, body = text.partition("\n---\n")
    if not header.startswith("---\n") or not sep or not body.strip() or len(header) > 2048:
        raise Rejected("expected YAML frontmatter and a nonempty body")
    try:
        node = yaml.compose(header[4:], Loader=yaml.BaseLoader)
    except (yaml.YAMLError, RecursionError) as exc:
        raise Rejected("malformed frontmatter") from exc
    fields = {}
    if not isinstance(node, yaml.MappingNode):
        raise Rejected("expected frontmatter mapping")
    for key, value in node.value:
        if not isinstance(key, yaml.ScalarNode) or not isinstance(value, yaml.ScalarNode):
            raise Rejected("expected scalar fields")
        if key.value not in ("name", "category", "description") or key.value in fields:
            raise Rejected("unknown or repeated field")
        fields[key.value] = value.value
    description = fields.get("description", "").strip()
    if (
        fields.get("name") != name
        or not description
        or len(description) > 240
        or len(description.splitlines()) > 1
    ):
        raise Rejected("wrong name or invalid description")
    if (require_category or "category" in fields) and fields.get("category") not in CATEGORIES:
        raise Rejected("unsupported category")
    scan(text)
    scan(description)
    return Guide(description, header + sep, body)


def replace_once(body, old, new):
    """Find one exact span, whitespace-insensitive span, or close line block. Never pick a tie."""
    if not isinstance(old, str) or not isinstance(new, str) or not old.strip() or not new.strip():
        raise Rejected("supply nonempty old_text and new_text")
    if max(len(old), len(new)) > MAX_BYTES:
        raise Rejected("patch too large")
    start = body.find(old)
    if start != -1:
        if body.find(old, start + 1) != -1:
            raise Rejected("ambiguous patch")
        end, method = start + len(old), "exact"
    else:
        # Recover original offsets from a comparison with whitespace collapsed.
        tokens = list(re.finditer(r"\S+", body))
        words = old.split()
        key = " ".join(words)
        flat = " ".join(m.group() for m in tokens)
        pos = flat.find(key)
        if pos >= 0:
            if flat.find(key, pos + 1) >= 0:
                raise Rejected("ambiguous patch")
            index = flat.count(" ", 0, pos)
            start = tokens[index].start() + pos - (flat.rfind(" ", 0, pos) + 1)
            last = pos + len(key) - 1
            end = tokens[index + len(words) - 1].start() + last - flat.rfind(" ", 0, last)
            method = "whitespace"
        else:
            if not 24 <= len(key) <= 1024 or len(old.splitlines()) > 12:
                raise Rejected("no safe match")
            lines = body.splitlines(keepends=True)
            width = len(old.strip().splitlines())
            scores, offset = [], 0
            for i, line in enumerate(lines[: len(lines) - width + 1]):
                window = "".join(lines[i : i + width])
                candidate = " ".join(window.split())
                if len(candidate) <= 1.16 * len(key) and len(candidate) >= 0.86 * len(key):
                    matcher = SequenceMatcher(None, key, candidate)
                    if matcher.quick_ratio() >= 0.87:
                        score = matcher.ratio()
                        if score >= 0.87:
                            scores.append(
                                (
                                    score,
                                    offset + len(window) - len(window.lstrip()),
                                    offset + len(window.rstrip()),
                                )
                            )
                offset += len(line)
            scores.sort(reverse=True)
            if not scores or scores[0][0] < 0.93:
                raise Rejected("no safe match")
            if len(scores) > 1 and scores[0][0] - scores[1][0] < 0.05:
                raise Rejected("ambiguous patch")
            _, start, end = scores[0]
            method = "fuzzy"
    updated = body[:start] + new + body[end:]
    if updated == body:
        raise Rejected("no change")
    return updated, method


def atomic_write(path, text):
    """Flush in the destination directory. Readers see either the old or the complete new file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(text.encode("utf-8"))
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


class SkillStore:
    """One runtime per private overlay. Only approved project guides supply supporting files."""

    def __init__(self, seeds, overlay):
        self.seeds = Path(seeds).resolve(strict=True)
        self.overlay = Path(overlay).absolute()
        if (
            self.overlay.is_symlink()
            or self.overlay.resolve().is_relative_to(self.seeds)
            or self.seeds.is_relative_to(self.overlay.resolve())
        ):
            raise Rejected("use a separate, private overlay")
        self.overlay.mkdir(parents=True, mode=0o700, exist_ok=True)
        self._lock = threading.RLock()
        self._cache = {}

    def _path(self, name):
        validate_name(name)
        folder = self.overlay / name
        if folder.is_symlink() or (folder / "SKILL.md").is_symlink():
            raise Rejected("invalid skill path")
        return folder / "SKILL.md"

    def _load(self, name):
        path = self._path(name)
        seed = self.seeds / name / "SKILL.md"
        if not path.exists():
            path = seed
        if not path.exists():
            return None
        if path.parent.is_symlink() or path.is_symlink():
            raise Rejected("invalid skill path")
        stat = path.stat()
        stamp = (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        if name not in self._cache or self._cache[name][0] != stamp:
            self._cache[name] = stamp, parse(name, bounded_read(path), require_category=not seed.exists())
        return self._cache[name][1]

    def session(self, reserved=()):
        with self._lock:
            names = {
                p.parent.name for root in (self.seeds, self.overlay) for p in root.glob("*/SKILL.md")
            }
            guides = {name: self._load(name) for name in sorted(names)}
            return SkillSession(self, guides, frozenset(reserved))

    def commit(self, name, previous, text):
        with self._lock:
            path = self._path(name)
            if previous != self._load(name):
                raise Rejected("skill changed since snapshot")
            guide = parse(name, text, require_category=previous is None)
            path.parent.mkdir(exist_ok=True, mode=0o700)
            atomic_write(path, guide.header + guide.body)
            self._cache.pop(name, None)


@dataclass
class SkillSession:
    store: SkillStore
    guides: dict[str, Guide]
    reserved: frozenset
    opened: set[str] = field(default_factory=set)
    written: set[str] = field(default_factory=set)

    def index(self):
        return "\n".join(
            f"{name} | description: {guide.description}" for name, guide in self.guides.items()
        )

    def view(self, name, resource=""):
        validate_name(name)
        if name not in self.guides:
            raise Rejected("unknown skill in this conversation")
        folder = self.store.seeds / name
        if resource:
            if (
                name not in self.opened
                or not isinstance(resource, str)
                or not SUPPORT.fullmatch(resource)
            ):
                raise Rejected("open the guide first and choose a listed resource")
            path = folder / resource
            if folder.is_symlink() or path.parent.is_symlink():
                raise Rejected("invalid resource path")
            data = bounded_read(path)
            scan(data)
            return data
        resources = []
        if not folder.is_symlink():
            for subdir in ("references", "templates", "assets"):
                child = folder / subdir
                if child.is_dir() and not child.is_symlink():
                    resources.extend(
                        f"{subdir}/{p.name}"
                        for p in child.iterdir()
                        if SUPPORT.fullmatch(f"{subdir}/{p.name}") and p.is_file() and not p.is_symlink()
                    )
        self.opened.add(name)
        files = "\nResources: " + ", ".join(sorted(resources)) if resources else ""
        guide = self.guides[name]
        return guide.header + guide.body + files

    def manage(self, action, name, content="", old_text="", new_text=""):
        validate_name(name)
        if name in self.written or name in self.reserved:
            raise Rejected("reserved or already changed in this conversation")
        previous = self.guides.get(name)
        if action == "create":
            if previous or old_text or new_text:
                raise Rejected("name conflict or unexpected patch fields")
            method = "create"
        elif action == "patch":
            if name not in self.opened or not previous or content:
                raise Rejected("patch only an opened skill body")
            body, method = replace_once(previous.body, old_text, new_text)
            content = previous.header + body
        else:
            raise Rejected("invalid action")
        revision = self.store.commit(name, previous, content)
        self.written.add(name)
        if revision:
            return f"Queued {name} ({method}) for review: {revision}. No active change."
        return f"Saved {name} ({method}). Visible in the next investigation."
