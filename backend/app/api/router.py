from fastapi import APIRouter

from app.api.health import router as health_router
from app.api.model_selection import router as model_selection_router
from app.modules.agents.router import router as agents_router
from app.modules.agents.skill_sessions import router as skill_sessions_router
from app.modules.auth.router import router as auth_router
from app.modules.decks.design import router as design_router
from app.modules.decks.router import router as decks_router
from app.modules.desktop.router import router as desktop_router
from app.modules.documents.local_file_router import router as local_files_router
from app.modules.documents.router import router as documents_router
from app.modules.image_decks.router import router as image_decks_router
from app.modules.knowledge.router import router as knowledge_router
from app.modules.media.router import router as media_router
from app.modules.outlines.proposal import router as proposal_router
from app.modules.outlines.router import router as outlines_router
from app.modules.projects.router import router as projects_router
from app.modules.travel.router import router as travel_router
from app.modules.workbench.router import router as workbench_router

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(health_router)
api_router.include_router(auth_router)
api_router.include_router(model_selection_router)
api_router.include_router(design_router)
api_router.include_router(projects_router)
api_router.include_router(outlines_router)
api_router.include_router(proposal_router)
api_router.include_router(decks_router)
api_router.include_router(media_router)
api_router.include_router(travel_router)
api_router.include_router(agents_router)
api_router.include_router(skill_sessions_router)
api_router.include_router(image_decks_router)
api_router.include_router(documents_router)
api_router.include_router(local_files_router)
api_router.include_router(knowledge_router)
api_router.include_router(desktop_router)
api_router.include_router(workbench_router)
