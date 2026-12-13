"""Application services: one method per tool, always answering with a `ToolEnvelope`.

They depend only on ports and know nothing about MCP or HTTP. The names below are what the
composition root builds; everything else is internal.
"""

from haso_house.usecases.actuation import ActuationDeps
from haso_house.usecases.admission import Admission
from haso_house.usecases.agent_scenes import SCENES_RELOAD_S, AgentScenes
from haso_house.usecases.announcements import AnnouncementPull, AnnouncementService
from haso_house.usecases.answers import AnswerMemory
from haso_house.usecases.control import ControlService, FastPathService
from haso_house.usecases.location import LocationService
from haso_house.usecases.muting import MutedVolumes
from haso_house.usecases.operator import ExplainService, OperatorService
from haso_house.usecases.reads import ReadService
from haso_house.usecases.scene_saving import SceneService
from haso_house.usecases.undo import UndoMemory
from haso_house.usecases.vocabulary import Vocabulary
from haso_house.usecases.weather import WeatherService

__all__ = [
    "SCENES_RELOAD_S",
    "ActuationDeps",
    "Admission",
    "AgentScenes",
    "AnnouncementPull",
    "AnnouncementService",
    "AnswerMemory",
    "ControlService",
    "ExplainService",
    "FastPathService",
    "LocationService",
    "MutedVolumes",
    "OperatorService",
    "ReadService",
    "SceneService",
    "UndoMemory",
    "Vocabulary",
    "WeatherService",
]
