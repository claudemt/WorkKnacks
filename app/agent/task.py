from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, eq=False)
class TaskContext:

    project_root: Path
    task_id: str
    session_id: str | None
    generation: int
    agent: Any

    @classmethod
    def create(cls, agent: Any, *, generation: int, session_id: str | None) -> 'TaskContext':
        return cls(
            project_root=Path(agent.root),
            task_id=uuid.uuid4().hex,
            session_id=session_id,
            generation=generation,
            agent=agent,
        )

    def matches(self, *, project_root: str | Path | None, generation: int) -> bool:

        if generation != self.generation:
            return False
        if project_root is None:
            return False
        try:
            same = Path(project_root).expanduser().resolve() == self.project_root
        except OSError:
            return False
        return same
