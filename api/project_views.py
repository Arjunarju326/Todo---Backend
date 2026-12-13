from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import CalendarEvent, Project, Task, TaskCategory
from .project_links import project_for_name
from .serializers import CalendarEventSerializer, ProjectSerializer

CATEGORIES = {choice for choice, _label in TaskCategory.choices}


def _parse_when(value):
    if value in (None, ""):
        return None
    parsed = parse_datetime(str(value))
    if parsed is None:
        return False
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
    return parsed


def _owned_project(user, project_id):
    if project_id in (None, "", "null"):
        return None, None
    project = Project.objects.filter(id=project_id, user=user).first()
    if not project:
        return None, "Project not found"
    return project, None


def _owned_task(user, task_id):
    if task_id in (None, "", "null"):
        return None, None
    task = Task.objects.filter(id=task_id, user=user).first()
    if not task:
        return None, "Task not found"
    return task, None


class ProjectsView(APIView):
    def get(self, request):
        projects = Project.objects.filter(user=request.user)
        return Response({"success": True, "projects": ProjectSerializer(projects, many=True).data})

    def post(self, request):
        data = request.data
        name = (data.get("name") or "").strip()
        if not name:
            return Response({"success": False, "error": "Name is required"}, status=status.HTTP_400_BAD_REQUEST)
        if len(name) > 255:
            return Response({"success": False, "error": "Name is too long"}, status=status.HTTP_400_BAD_REQUEST)
        category = (data.get("category") or "WORK").upper()
        if category not in CATEGORIES:
            return Response({"success": False, "error": "Unknown category"}, status=status.HTTP_400_BAD_REQUEST)
        deadline = _parse_when(data.get("deadline"))
        if deadline is False:
            return Response({"success": False, "error": "Deadline is not a valid date"}, status=status.HTTP_400_BAD_REQUEST)
        existing, _created = project_for_name(Project, request.user.id, name, category)
        if not _created:
            return Response(
                {"success": False, "error": "A project with this name already exists"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if data.get("description"):
            existing.description = str(data.get("description"))[:4000]
        existing.deadline = deadline
        existing.save()
        return Response(
            {"success": True, "project": ProjectSerializer(existing).data},
            status=status.HTTP_201_CREATED,
        )

    def put(self, request):
        data = request.data
        project_id = data.get("id") or data.get("_id")
        project = Project.objects.filter(id=project_id, user=request.user).first()
        if not project:
            return Response({"success": False, "error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)
        if "name" in data:
            name = (data.get("name") or "").strip()
            if not name:
                return Response({"success": False, "error": "Name is required"}, status=status.HTTP_400_BAD_REQUEST)
            clash = Project.objects.filter(user=request.user).exclude(id=project.id)
            if any(item.name.strip().lower() == name.lower() for item in clash):
                return Response(
                    {"success": False, "error": "A project with this name already exists"},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            project.name = name[:255]
        if "description" in data:
            project.description = str(data.get("description") or "")[:4000]
        if "category" in data:
            category = (data.get("category") or "").upper()
            if category not in CATEGORIES:
                return Response({"success": False, "error": "Unknown category"}, status=status.HTTP_400_BAD_REQUEST)
            project.category = category
        if "deadline" in data:
            deadline = _parse_when(data.get("deadline"))
            if deadline is False:
                return Response({"success": False, "error": "Deadline is not a valid date"}, status=status.HTTP_400_BAD_REQUEST)
            project.deadline = deadline
        project.save()
        return Response({"success": True, "project": ProjectSerializer(project).data})

    def delete(self, request):
        project_id = request.GET.get("id")
        project = Project.objects.filter(id=project_id, user=request.user).first()
        if not project:
            return Response({"success": False, "error": "Project not found"}, status=status.HTTP_404_NOT_FOUND)
        project.delete()
        return Response({"success": True})


class CalendarEventsView(APIView):
    def get(self, request):
        events = CalendarEvent.objects.filter(user=request.user).select_related("project", "source_task")
        return Response({"success": True, "events": CalendarEventSerializer(events, many=True).data})

    def post(self, request):
        data = request.data
        title = (data.get("title") or "").strip()
        if not title:
            return Response({"success": False, "error": "Title is required"}, status=status.HTTP_400_BAD_REQUEST)
        starts = _parse_when(data.get("startsAt") or data.get("starts_at"))
        if not starts:
            return Response({"success": False, "error": "Start time is required"}, status=status.HTTP_400_BAD_REQUEST)
        ends = _parse_when(data.get("endsAt") if "endsAt" in data else data.get("ends_at"))
        if ends is False:
            return Response({"success": False, "error": "End time is not a valid date"}, status=status.HTTP_400_BAD_REQUEST)
        if ends and ends < starts:
            return Response({"success": False, "error": "End time is before the start time"}, status=status.HTTP_400_BAD_REQUEST)
        category = (data.get("category") or "PERSONAL").upper()
        if category not in CATEGORIES:
            return Response({"success": False, "error": "Unknown category"}, status=status.HTTP_400_BAD_REQUEST)
        project, error = _owned_project(request.user, data.get("projectId") or data.get("project_id"))
        if error:
            return Response({"success": False, "error": error}, status=status.HTTP_404_NOT_FOUND)
        source, error = _owned_task(request.user, data.get("sourceTaskId") or data.get("source_task_id"))
        if error:
            return Response({"success": False, "error": error}, status=status.HTTP_404_NOT_FOUND)
        event = CalendarEvent.objects.create(
            user=request.user,
            title=title[:255],
            description=str(data.get("description") or "")[:4000],
            starts_at=starts,
            ends_at=ends,
            category=category,
            project=project,
            source_task=source,
        )
        return Response(
            {"success": True, "event": CalendarEventSerializer(event).data},
            status=status.HTTP_201_CREATED,
        )

    def put(self, request):
        data = request.data
        event_id = data.get("id") or data.get("_id")
        event = CalendarEvent.objects.filter(id=event_id, user=request.user).first()
        if not event:
            return Response({"success": False, "error": "Event not found"}, status=status.HTTP_404_NOT_FOUND)
        if "title" in data:
            title = (data.get("title") or "").strip()
            if not title:
                return Response({"success": False, "error": "Title is required"}, status=status.HTTP_400_BAD_REQUEST)
            event.title = title[:255]
        if "description" in data:
            event.description = str(data.get("description") or "")[:4000]
        if "startsAt" in data or "starts_at" in data:
            starts = _parse_when(data.get("startsAt") or data.get("starts_at"))
            if not starts:
                return Response({"success": False, "error": "Start time is required"}, status=status.HTTP_400_BAD_REQUEST)
            event.starts_at = starts
        if "endsAt" in data or "ends_at" in data:
            ends = _parse_when(data.get("endsAt") if "endsAt" in data else data.get("ends_at"))
            if ends is False:
                return Response({"success": False, "error": "End time is not a valid date"}, status=status.HTTP_400_BAD_REQUEST)
            event.ends_at = ends
        if event.ends_at and event.ends_at < event.starts_at:
            return Response({"success": False, "error": "End time is before the start time"}, status=status.HTTP_400_BAD_REQUEST)
        if "category" in data:
            category = (data.get("category") or "").upper()
            if category not in CATEGORIES:
                return Response({"success": False, "error": "Unknown category"}, status=status.HTTP_400_BAD_REQUEST)
            event.category = category
        if "projectId" in data or "project_id" in data:
            project, error = _owned_project(request.user, data.get("projectId", data.get("project_id")))
            if error:
                return Response({"success": False, "error": error}, status=status.HTTP_404_NOT_FOUND)
            event.project = project
        if "sourceTaskId" in data or "source_task_id" in data:
            source, error = _owned_task(request.user, data.get("sourceTaskId", data.get("source_task_id")))
            if error:
                return Response({"success": False, "error": error}, status=status.HTTP_404_NOT_FOUND)
            event.source_task = source
        event.save()
        return Response({"success": True, "event": CalendarEventSerializer(event).data})

    def delete(self, request):
        event_id = request.GET.get("id")
        event = CalendarEvent.objects.filter(id=event_id, user=request.user).first()
        if not event:
            return Response({"success": False, "error": "Event not found"}, status=status.HTTP_404_NOT_FOUND)
        event.delete()
        return Response({"success": True})
