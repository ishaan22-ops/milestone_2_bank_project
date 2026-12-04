"""Versioned prompt templates loaded from the repository's prompts/ folder.

File naming: ``<template_id>.v<version>.yaml``. Each file declares its own
``id`` and ``version``; the service records the exact version used in every
audit entry. ``RAG_PROMPT_VERSION=latest`` selects the highest version.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_FILE_RE = re.compile(r"^(?P<id>[a-z0-9_]+)\.v(?P<version>\d+)\.ya?ml$")


@dataclass(frozen=True)
class PromptTemplate:
    id: str
    version: int
    description: str
    system: str
    user: str
    few_shot: list[dict] = field(default_factory=list)
    path: str = ""

    @property
    def label(self) -> str:
        return f"{self.id}.v{self.version}"

    def render(self, **values: str) -> list[dict]:
        """Build chat messages. Placeholders use {name}; JSON braces elsewhere are left alone."""

        def fill(text: str) -> str:
            for key, value in values.items():
                text = text.replace("{" + key + "}", value)
            return text

        messages = [{"role": "system", "content": fill(self.system).strip()}]
        for shot in self.few_shot:
            messages.append({"role": "user", "content": fill(shot["user"]).strip()})
            messages.append({"role": "assistant", "content": shot["assistant"].strip()})
        messages.append({"role": "user", "content": fill(self.user).strip()})
        return messages


class PromptRegistry:
    def __init__(self, directory: str | Path):
        self.directory = Path(directory)
        self.templates: dict[tuple[str, int], PromptTemplate] = {}
        self.reload()

    def reload(self) -> None:
        self.templates.clear()
        if not self.directory.is_dir():
            return
        for path in sorted(self.directory.iterdir()):
            match = _FILE_RE.match(path.name)
            if not match:
                continue
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
            template = PromptTemplate(
                id=data["id"],
                version=int(data["version"]),
                description=data.get("description", ""),
                system=data["system"],
                user=data["user"],
                few_shot=data.get("few_shot") or [],
                path=path.name,
            )
            if (template.id, template.version) != (match["id"], int(match["version"])):
                raise ValueError(f"{path.name}: id/version inside the file do not match the file name")
            self.templates[(template.id, template.version)] = template

    def get(self, template_id: str, version: str | int = "latest") -> PromptTemplate:
        versions = sorted(v for (tid, v) in self.templates if tid == template_id)
        if not versions:
            raise KeyError(f"No prompt template named {template_id!r} in {self.directory}")
        chosen = versions[-1] if str(version) == "latest" else int(str(version).lstrip("v"))
        if (template_id, chosen) not in self.templates:
            raise KeyError(f"{template_id} has no version {version}; available: {versions}")
        return self.templates[(template_id, chosen)]

    def catalogue(self) -> list[dict]:
        return [{"id": t.id, "version": t.version, "file": t.path, "description": t.description, "few_shot_examples": len(t.few_shot)}
                for t in sorted(self.templates.values(), key=lambda t: (t.id, t.version))]
