"""Authenticated registry administration."""

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..auth import Authed, Principal
from ..context import AppContext, instance_ctx
from ..errors import ApiError

router = APIRouter(prefix="/v1/books", tags=["books"], dependencies=[Authed])


class BookIn(BaseModel):
    name: str


@router.get("")
def list_books(c: AppContext = Depends(instance_ctx), actor: Principal = Authed):
    books = c.books.list()
    if actor.kind == "agent" and actor.book_scope is not None:
        books = [book for book in books if book["id"] in actor.book_scope]
    return {"books": books}


@router.post("", status_code=201)
def create_book(body: BookIn, c: AppContext = Depends(instance_ctx), actor: Principal = Authed):
    if actor.kind == "agent" and actor.book_scope is not None:
        raise ApiError("forbidden", "this agent connection is restricted to selected books", 403)
    return c.books.create(body.name)


@router.patch("/{book_id}")
def rename_book(book_id: str, body: BookIn, c: AppContext = Depends(instance_ctx), actor: Principal = Authed):
    if actor.kind == "agent" and not actor.can_access_book(book_id):
        raise ApiError("forbidden", "this agent connection is not allowed to access this book", 403)
    return c.books.rename(book_id, body.name)
