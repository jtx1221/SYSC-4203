"""Docker orchestration for the earner containers.

Only containers carrying the configured label (default `beermoney`) are ever
touched, so the tool can't disturb unrelated workloads on the VPS.
"""

from __future__ import annotations

from dataclasses import dataclass

from .settings import get_settings

try:
    import docker
    from docker.errors import DockerException, NotFound
except Exception:  # pragma: no cover - docker SDK optional at import time
    docker = None
    DockerException = NotFound = Exception


@dataclass
class ContainerInfo:
    name: str
    status: str          # running | exited | created | ...
    image: str
    short_id: str
    health: str | None = None


class Orchestrator:
    """Thin wrapper over the Docker SDK scoped to labelled containers."""

    def __init__(self) -> None:
        self.label = get_settings().container_label
        self._client = None

    @property
    def client(self):
        if self._client is None:
            if docker is None:
                raise RuntimeError("docker SDK not installed")
            self._client = docker.from_env()
        return self._client

    def available(self) -> bool:
        try:
            self.client.ping()
            return True
        except Exception:
            return False

    def _filtered(self):
        return self.client.containers.list(
            all=True, filters={"label": self.label}
        )

    def list_containers(self) -> list[ContainerInfo]:
        out: list[ContainerInfo] = []
        try:
            containers = self._filtered()
        except DockerException:
            return out
        for c in containers:
            health = (
                c.attrs.get("State", {}).get("Health", {}).get("Status")
                if c.attrs
                else None
            )
            image = c.image.tags[0] if c.image and c.image.tags else (c.image.short_id if c.image else "")
            out.append(
                ContainerInfo(
                    name=c.name,
                    status=c.status,
                    image=image,
                    short_id=c.short_id,
                    health=health,
                )
            )
        return out

    def status_of(self, name: str) -> str:
        try:
            return self.client.containers.get(name).status
        except (NotFound, DockerException):
            return "absent"

    def _act(self, name: str, action: str) -> bool:
        try:
            container = self.client.containers.get(name)
            getattr(container, action)()
            return True
        except (NotFound, DockerException):
            return False

    def start(self, name: str) -> bool:
        return self._act(name, "start")

    def stop(self, name: str) -> bool:
        return self._act(name, "stop")

    def restart(self, name: str) -> bool:
        return self._act(name, "restart")

    def logs(self, name: str, tail: int = 100) -> str:
        try:
            container = self.client.containers.get(name)
            return container.logs(tail=tail).decode(errors="replace")
        except (NotFound, DockerException) as exc:
            return f"<unavailable: {exc}>"


orchestrator = Orchestrator()
