"""The agent scenes' one place in the composition: built ONLY when policy.yaml says `agent_scenes`.

With no such key there is no store, no book and no route: neither scene tool is listed, no sentence
names a scene, and the scenes file in `data_dir` is never opened. With it, the book reads the file
in a background service of its own (`AgentScenes.run`), and every change of the scenes cues the
nodes to list their tools again, through the voice mount's cue.
"""

from __future__ import annotations

from pathlib import Path

from haso_house import usecases
from haso_house.domain import PolicyDocument
from haso_house.ports import AgentSceneStore, ToolsCue
from haso_house.scene_store import SCENES_FILE, JsonSceneStore


def wire_scenes(
    policy: PolicyDocument,
    store: AgentSceneStore | None,
    data_dir: Path,
    deps: usecases.ActuationDeps,
    cue: ToolsCue,
) -> usecases.SceneService | None:
    """Return the scene service over its book, or None when policy.yaml keeps no scenes.

    `store` is a double's, or None for the scenes file of `data_dir`. The book asks the policy
    engine which lights a client may read, and the actuation path decides every run.
    """
    most = policy.max_agent_scenes
    if most is None:
        return None
    kept = store or JsonSceneStore(data_dir / SCENES_FILE)
    book = usecases.AgentScenes(kept, deps.policy, cue, deps.clock, deps.telemetry, most=most)
    return usecases.SceneService(deps, book, routines=policy.routines, clamps=policy.clamps)
