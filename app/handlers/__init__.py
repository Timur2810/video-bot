from aiogram import Router

from app.handlers import common, images, plan, script


def build_router() -> Router:
    router = Router(name="главный")
    router.include_router(common.router)
    router.include_router(plan.router)
    router.include_router(script.router)
    router.include_router(images.router)
    return router
