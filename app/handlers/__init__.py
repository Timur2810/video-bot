from aiogram import Router

from app.handlers import common, images


def build_router() -> Router:
    router = Router(name="главный")
    router.include_router(common.router)
    router.include_router(images.router)
    return router
