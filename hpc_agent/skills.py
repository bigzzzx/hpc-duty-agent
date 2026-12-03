"""Job investigation skills backed by text instructions and ordered tool steps."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from sqlite3 import Row

import yaml

from .store import Problem, Store, encode


SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
READ_TOOLS = {"list_jobs", "list_nodes", "inspect_log", "verify_job"}


def _parse_skill(document: str, workflow: dict) -> dict:
    if len(document.encode("utf-8")) > 12288:
        raise Problem(422, "SKILL.md 最大为 12 KiB。")
    lines = document.lstrip("\ufeff").splitlines()
    end = next((i for i, line in enumerate(lines[1:], 1) if line.strip() == "---"), None)
    if not lines or lines[0].strip() != "---" or end is None:
        raise Problem(422, "SKILL.md 需要以 YAML 元数据开头。")
    try:
        metadata = yaml.safe_load("\n".join(lines[1:end]))
    except (yaml.YAMLError, RecursionError):
        raise Problem(422, "SKILL.md 的 YAML 元数据无效。") from None
    if not isinstance(metadata, dict):
        raise Problem(422, "SKILL.md 需要 name 和 description。")
    name, description = metadata.get("name"), metadata.get("description")
    if not isinstance(name, str) or len(name) > 64 or not SKILL_NAME.fullmatch(name):
        raise Problem(422, "技能名须为 1–64 位小写字母、数字或单个连字符。")
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024:
        raise Problem(422, "技能说明须为 1–1024 个字符。")
    steps = workflow.get("steps") if isinstance(workflow, dict) else None
    if not isinstance(steps, list) or workflow.keys() != {"steps"} or not 1 <= len(steps) <= 6:
        raise Problem(422, "workflow.json 需要 1–6 个有序 steps。")
    for step in steps:
        if (not isinstance(step, dict) or step.keys() != {"role", "tool"}
                or not isinstance(step["role"], str) or not isinstance(step["tool"], str)
                or step["tool"] not in READ_TOOLS):
            raise Problem(422, "技能步骤须指定岗位和已注册的只读工具。")
    if steps[-1]["tool"] != "verify_job":
        raise Problem(422, "作业调查技能的最后一步须使用 verify_job 核证。")
    return {"name": name, "description": description.strip(), "document": document, "workflow": workflow}


def validate_skill_roles(skill: dict, config: dict) -> None:
    allowed = {role["name"]: role["tools"] for role in config["roles"]}
    for step in skill["workflow"]["steps"]:
        if step["tool"] not in allowed.get(step["role"], []):
            raise Problem(422, "技能步骤引用了当前岗位未授权的工具。")


@lru_cache(maxsize=1)
def _builtin_skills() -> dict[str, dict]:
    library = Path(__file__).with_name("skill_library")
    skills = {}
    for document in sorted(library.glob("*/SKILL.md")):
        workflow = json.loads(document.with_name("workflow.json").read_text(encoding="utf-8"))
        skill = _parse_skill(document.read_text(encoding="utf-8"), workflow)
        skills[skill["name"]] = skill
    return skills


class Skills:
    def __init__(self, store: Store, owner: str) -> None:
        self.store = store
        self.owner = owner

    @staticmethod
    def _entry(name: str, row: Row | None) -> dict:
        builtin = _builtin_skills().get(name)
        if builtin is not None:
            return {**builtin, "source": "builtin", "enabled": bool(row["enabled"]) if row else True}
        if not row:
            raise Problem(404, "技能不存在。")
        return {**json.loads(row["body"]), "source": "custom", "enabled": bool(row["enabled"])}

    def list(self) -> list[dict]:
        with self.store.connection() as db:
            rows = {row["name"]: row for row in db.execute(
                "SELECT name,body,enabled FROM investigation_skills WHERE owner=?", (self.owner,))}
        catalog = []
        for name in sorted(rows.keys() | _builtin_skills().keys()):
            entry = self._entry(name, rows.get(name))
            catalog.append({key: entry[key] for key in ("name", "description", "source", "enabled")})
        return catalog

    def get(self, name: str) -> dict:
        with self.store.connection() as db:
            row = db.execute("SELECT body,enabled FROM investigation_skills WHERE owner=? AND name=?",
                             (self.owner, name)).fetchone()
        return self._entry(name, row)

    def add(self, document: str, workflow: dict, config: dict) -> dict:
        skill = _parse_skill(document, workflow)
        validate_skill_roles(skill, config)
        name = skill["name"]
        if name in _builtin_skills():
            raise Problem(409, "技能名已被内置技能使用。")
        with self.store.connection(True) as db:
            inserted = db.execute("INSERT OR IGNORE INTO investigation_skills VALUES(?,?,?,0)",
                                  (self.owner, name, encode(skill))).rowcount
            if not inserted:
                raise Problem(409, "已有同名技能。")
        return {**skill, "source": "custom", "enabled": False}

    def set_enabled(self, name: str, enabled: bool, config: dict) -> dict:
        skill = self.get(name)
        if enabled:
            validate_skill_roles(skill, config)
        with self.store.connection(True) as db:
            if skill["source"] == "builtin":
                db.execute("INSERT INTO investigation_skills VALUES(?,?,NULL,?) "
                           "ON CONFLICT(owner,name) DO UPDATE SET enabled=excluded.enabled",
                           (self.owner, name, enabled))
            else:
                db.execute("UPDATE investigation_skills SET enabled=? WHERE owner=? AND name=?",
                           (enabled, self.owner, name))
        return {**skill, "enabled": enabled}
