"""Image-Namen zerlegen und Container einordnen."""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Ref:
    registry: str
    repo: str
    tag: str
    pinned: bool = False

    @property
    def key(self):
        """Eindeutiger Name ohne Tag, z. B. docker.io/library/nginx."""
        return f"{self.registry}/{self.repo}"

    @property
    def short(self):
        if self.registry != "docker.io":
            return self.key
        return self.repo.removeprefix("library/")


def parse(image):
    """None, wenn der Container nur auf eine nackte Image-ID zeigt."""
    if image.startswith("sha256:") or re.fullmatch(r"[0-9a-f]{12,64}", image):
        return None
    name, _, digest = image.partition("@")
    head, sep, last = name.rpartition("/")
    last, _, tag = last.partition(":")
    name = head + sep + last
    first, sep, rest = name.partition("/")
    if sep and ("." in first or ":" in first or first == "localhost"):
        registry, repo = first, rest
    else:
        registry, repo = "docker.io", name
    if registry in ("index.docker.io", "registry-1.docker.io"):
        registry = "docker.io"
    if registry == "docker.io" and "/" not in repo:
        repo = "library/" + repo
    return Ref(registry, repo, tag or "latest", bool(digest))


DB = re.compile(r"(postgres|postgis|timescaledb|mariadb|mysql|mongo|influxdb|redis|valkey|clickhouse|elasticsearch)")


def kind(ref):
    if ref is None:
        return "app"
    if ref.repo == "portainer/agent":
        return "agent"
    if re.fullmatch(r"portainer/portainer(-ce|-ee)?", ref.repo):
        return "portainer"
    return "db" if DB.search(ref.repo.rsplit("/", 1)[-1]) else "app"
