"""Regole per i file raggiungibili dall'assistente in un progetto."""
from __future__ import annotations

import ntpath
import os
import re
import stat
from pathlib import Path, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import db


Access = Literal["none", "read", "write"]
_INVALID = re.compile(r'[\x00-\x1f<>:"|?*]')
_reserved = getattr(ntpath, "isreserved", lambda part: PureWindowsPath(part).is_reserved())


def relative_path(value: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ValueError("Indica un percorso relativo alla cartella di lavoro.")
    normalized = value.replace("\\", "/")
    parts = [p for p in normalized.split("/") if p and p != "."]
    if normalized.startswith("/") or any(p.endswith((" ", ".")) or _INVALID.search(p) or _reserved(p) for p in parts):
        raise ValueError("Usa un percorso relativo senza '..', nomi riservati o collegamenti.")
    return Path(*parts)


class FolderRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=500)
    access: Access

    @field_validator("path")
    @classmethod
    def normalize(cls, value: str) -> str:
        path = relative_path(value.strip())
        if path == Path("."):
            raise ValueError("Per la cartella di lavoro usa la regola predefinita.")
        return path.as_posix()


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_access: Access = "read"
    rules: list[FolderRule] = Field(default_factory=list, max_length=80)

    @model_validator(mode="after")
    def distinct_paths(self):
        keys = {os.path.normcase(rule.path) for rule in self.rules}
        if len(keys) != len(self.rules):
            raise ValueError("Assegna una sola regola a ciascuna sottocartella.")
        return self

    def allows(self, rel: Path, access: Access = "read") -> bool:
        best, effective = -1, self.default_access
        for rule in self.rules:
            path = Path(rule.path)
            if len(path.parts) > best and rel.is_relative_to(path):
                best, effective = len(path.parts), rule.access
        return effective == "write" or effective == access


def for_project(project: dict | None) -> Policy | None:
    raw = (project or {}).get("folder_policy")
    if raw is None:
        return None
    return Policy.model_validate(db.jloads(raw) if isinstance(raw, str) else raw)


def check_model(model: str, project: dict | None) -> None:
    if model.startswith("cli:") and for_project(project):
        raise ValueError("Questo progetto usa i permessi cartella. Scegli un modello locale o API.")


def direct_target(root: Path, rel: Path) -> Path:
    """Valida il percorso fisico senza attraversare alias di file o cartelle."""
    target = root / rel
    if not target.is_relative_to(root) or target.resolve() != target:
        raise PermissionError("Il percorso attraversa un collegamento o esce dalla cartella di lavoro.")
    current = root
    for part in rel.parts:
        current /= part
        try:
            st = current.lstat()
        except FileNotFoundError:
            break
        attributes = getattr(st, "st_file_attributes", 0)
        if (stat.S_ISLNK(st.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (stat.S_ISREG(st.st_mode) and st.st_nlink > 1)):
            raise PermissionError("Il percorso contiene un collegamento a un altro file o cartella.")
    return target


def checked_target(root: Path, path: str, policy: Policy, access: Access = "read") -> Path:
    rel = relative_path(path)
    if not policy.allows(rel, access):
        raise PermissionError("L'accesso richiesto è bloccato dai permessi cartella del progetto.")
    target = direct_target(root, rel)
    if access == "write":
        for parent in rel.parents:
            if (root / parent).exists():
                break
            if not policy.allows(parent, "write"):
                raise PermissionError("La cartella mancante non può essere creata con i permessi del progetto.")
    return target
