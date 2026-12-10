"""Read and replace the current account's saved preference snapshot."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.auth.http import current_actor, parse_json, require_mutation
from app.auth.repository import Actor
from app.preferences import repository
from app.preferences.model import AccountPreferences
from app.preferences.schemas import PreferencesInput


router = APIRouter(prefix="/api/v1/me/preferences")


def check_expected_account(request: Request, actor: Actor) -> UUID:
    values = request.headers.getlist("x-preferences-account")
    if len(values) != 1 or len(values[0]) != 36:
        raise HTTPException(422)
    try:
        expected = UUID(values[0])
    except ValueError as error:
        raise HTTPException(422) from error
    if str(expected) != values[0]:
        raise HTTPException(422)
    if expected != actor.id:
        raise HTTPException(409, "Сессия аккаунта изменилась")
    return actor.id


def read_account(request: Request, actor: Annotated[Actor, Depends(current_actor)]) -> UUID:
    return check_expected_account(request, actor)


def write_account(request: Request, actor: Annotated[Actor, Depends(require_mutation)]) -> UUID:
    return check_expected_account(request, actor)


async def read_preferences(request: Request) -> PreferencesInput:
    return await parse_json(request, PreferencesInput)


@router.get("", operation_id="getAccountPreferences")
def get_preferences(request: Request, user_id: Annotated[UUID, Depends(read_account)]) -> AccountPreferences | None:
    with request.app.state.engine.connect() as connection:
        return repository.get(connection, user_id)


@router.put("", operation_id="saveAccountPreferences")
def save_preferences(request: Request, user_id: Annotated[UUID, Depends(write_account)],
                     data: Annotated[PreferencesInput, Depends(read_preferences)]) -> AccountPreferences:
    preferences = data.snapshot()
    with request.app.state.engine.begin() as connection:
        repository.save(connection, user_id, preferences)
    return preferences
