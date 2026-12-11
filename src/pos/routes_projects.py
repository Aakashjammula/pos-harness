"""REST routes for Chat Mode Projects and their knowledge files."""

from __future__ import annotations

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel

from pos import projects

router = APIRouter(prefix="/projects", tags=["projects"])


class ProjectCreateBody(BaseModel):
    name: str
    instructions: str = ""


class ProjectUpdateBody(BaseModel):
    name: str | None = None
    instructions: str | None = None


class AssignSessionBody(BaseModel):
    session_id: str
    project_id: str | None = None


@router.get("")
def list_projects():
    """Lists all Chat Mode Projects with their uploaded knowledge files."""
    return {"projects": projects.list_projects()}


@router.post("")
def create_project(body: ProjectCreateBody):
    """Creates a new Chat Mode Project."""
    try:
        project = projects.create_project(body.name, body.instructions)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"project": project}


@router.post("/assign")
def assign_session(body: AssignSessionBody):
    """Assigns a session to a project, or clears the assignment when project_id is null."""
    try:
        projects.assign_session(body.session_id, body.project_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    assigned = projects.get_session_project(body.session_id)
    return {
        "session_id": body.session_id,
        "project_id": assigned["id"] if assigned else None,
        "project": assigned,
    }


@router.get("/session/{session_id}")
def get_session_project(session_id: str):
    """Returns the project assigned to a chat session, or null."""
    return {"project": projects.get_session_project(session_id)}


@router.get("/{project_id}")
def get_project(project_id: str):
    """Returns a single project and its knowledge files."""
    try:
        project = projects.get_project(project_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
    return {"project": project}


@router.patch("/{project_id}")
def update_project(project_id: str, body: ProjectUpdateBody):
    """Updates a project's name and/or custom instructions."""
    try:
        project = projects.update_project(
            project_id,
            name=body.name,
            instructions=body.instructions,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if project is None:
        raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
    return {"project": project}


@router.delete("/{project_id}")
def delete_project(project_id: str):
    """Deletes a project and its knowledge files."""
    try:
        deleted = projects.delete_project(project_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
    return {"deleted": True, "id": project_id}


@router.post("/{project_id}/files")
async def upload_project_file(project_id: str, file: UploadFile = File(...)):
    """Uploads a reference file (max 2 MB) to a project."""
    filename = file.filename or ""
    data = await file.read(projects.MAX_FILE_BYTES + 1)
    if len(data) > projects.MAX_FILE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum size of {projects.MAX_FILE_BYTES // (1024 * 1024)} MB.",
        )
    try:
        saved = projects.save_project_file(project_id, filename, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    return {"file": saved, "files": projects.list_project_files(project_id)}


@router.delete("/{project_id}/files/{filename}")
def delete_project_file(project_id: str, filename: str):
    """Deletes a single reference file from a project."""
    try:
        deleted = projects.delete_project_file(project_id, filename)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if not deleted:
        raise HTTPException(status_code=404, detail=f"File '{filename}' not found.")
    return {"deleted": True, "filename": filename, "files": projects.list_project_files(project_id)}
