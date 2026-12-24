"""Only the ASGI gateway can set verified_viewer. No client headers are trusted."""

from datasette import hookimpl


@hookimpl
def actor_from_request(request):
    if request.scope.get("verified_viewer") is True:
        return {"id": "viewer"}
