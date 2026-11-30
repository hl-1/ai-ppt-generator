from app.modules.agents.models import (
    AgentArtifact,
    AgentCall,
    AgentConversation,
    AgentDecision,
    AgentDependency,
    AgentDispatch,
    AgentEvent,
    AgentMessage,
    AgentRun,
    AgentStep,
)
from app.modules.auth.models import User
from app.modules.decks.models import Slide
from app.modules.documents.models import DocumentFile, DocumentRun
from app.modules.image_decks.content_models import ContentCheckpoint
from app.modules.knowledge.models import (
    KnowledgeBackfill,
    KnowledgeChunk,
    KnowledgeContext,
    KnowledgeIngestEvent,
    KnowledgeItem,
    KnowledgeJob,
    KnowledgeMembership,
    KnowledgeParse,
    KnowledgeRendition,
    KnowledgeSearchIndex,
    KnowledgeSource,
    KnowledgeSpace,
    KnowledgeVersion,
    RagRun,
)
from app.modules.outlines.models import ProjectOutline
from app.modules.projects.artifact_models import ProjectArtifact
from app.modules.projects.models import Project, ProjectSource
from app.modules.travel.models import TravelResearch
from app.modules.workbench.models import WorkbenchConversation, WorkbenchTask

__all__ = [
    "KnowledgeContext",
    "KnowledgeSearchIndex",
    "KnowledgeBackfill",
    "KnowledgeIngestEvent",
    "KnowledgeRendition",
    "KnowledgeSource",
    "WorkbenchConversation",
    "WorkbenchTask",
    "KnowledgeChunk",
    "KnowledgeItem",
    "KnowledgeJob",
    "KnowledgeMembership",
    "KnowledgeParse",
    "KnowledgeSpace",
    "KnowledgeVersion",
    "RagRun",
    "ContentCheckpoint",
    "DocumentFile",
    "DocumentRun",
    "Project",
    "ProjectArtifact",
    "ProjectOutline",
    "ProjectSource",
    "Slide",
    "TravelResearch",
    "User",
    "AgentCall",
    "AgentDecision",
    "AgentDependency",
    "AgentDispatch",
    "AgentArtifact",
    "AgentConversation",
    "AgentEvent",
    "AgentMessage",
    "AgentRun",
    "AgentStep",
]

from app.modules.knowledge.capture import install_capture

install_capture()
