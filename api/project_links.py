"""Map legacy task tags onto Project and CalendarEvent rows.

Tags are never rewritten. Classic task lists and Niva keep reading them.
Category labels such as Work are not projects; a task with no project tag
stays unassigned.
"""

from django.utils import timezone

RESERVED_EXACT = {"milestone", "event", "niva"}
NOTE_PREFIX = "note:"
PROJECT_PREFIX = "project:"
CATEGORIES = {"WORK", "PERSONAL", "FINANCE", "LEARNING"}


def classify_tags(tags):
    """Return (project_name, is_event, is_milestone).

    ``project:Name`` is Niva's explicit project link and wins over a free-form
    tag. A bare tag such as ``Website`` is the name the PC UI used. ``event``,
    ``milestone``, ``niva``, and ``note:<id>`` are markers, not project names.
    """
    explicit = []
    free = []
    is_event = False
    is_milestone = False
    for raw in tags or []:
        if not isinstance(raw, str):
            continue
        tag = raw.strip()
        if not tag:
            continue
        low = tag.lower()
        if low == "event":
            is_event = True
            continue
        if low == "milestone":
            is_milestone = True
            continue
        if low in RESERVED_EXACT or low.startswith(NOTE_PREFIX):
            continue
        if low.startswith(PROJECT_PREFIX):
            name = tag.split(":", 1)[1].strip()
            if name:
                explicit.append(name[:255])
            continue
        free.append(tag[:255])
    project_name = explicit[0] if explicit else (free[0] if free else None)
    return project_name, is_event, is_milestone


def _category(value):
    text = (value or "PERSONAL").upper()
    return text if text in CATEGORIES else "PERSONAL"


def project_for_name(Project, user_id, name, category):
    """Find this user's project by case-insensitive name, or create it.

    The first spelling we see is kept. Later tags that differ only by case
    join that same project instead of forking a second record.
    """
    existing = None
    for project in Project.objects.filter(user_id=user_id):
        if (project.name or "").strip().lower() == name.strip().lower():
            existing = project
            break
    if existing:
        return existing, False
    project = Project.objects.create(
        user_id=user_id,
        name=name.strip()[:255],
        description="",
        category=_category(category),
    )
    return project, True


def backfill_links(Task, Project, CalendarEvent):
    """Attach projects and copy event-tagged tasks. Tags and task text stay put."""
    stats = {"projects": 0, "linked": 0, "milestones": 0, "events": 0, "skipped": 0}
    for task in Task.objects.all().iterator():
        if not task.user_id:
            stats["skipped"] += 1
            continue
        name, is_event, is_milestone = classify_tags(task.tags)
        update = []
        if name and not task.project_id:
            project, created = project_for_name(Project, task.user_id, name, task.category)
            task.project_id = project.id
            update.append("project")
            stats["linked"] += 1
            if created:
                stats["projects"] += 1
        if is_milestone and not task.is_milestone:
            task.is_milestone = True
            update.append("is_milestone")
            stats["milestones"] += 1
        if update:
            task.save(update_fields=update)
        if is_event and not CalendarEvent.objects.filter(source_task_id=task.id).exists():
            starts = task.due_date or task.created_at or timezone.now()
            project_id = task.project_id
            CalendarEvent.objects.create(
                user_id=task.user_id,
                title=(task.title or "Event")[:255],
                description=task.description or "",
                starts_at=starts,
                ends_at=None,
                category=_category(task.category),
                project_id=project_id,
                source_task_id=task.id,
            )
            stats["events"] += 1
    return stats


def attach_task_links(task, *, project_id=None, project_id_set=False, is_milestone=None):
    """Apply an explicit project id, otherwise a project tag, without editing tags."""
    from api.models import CalendarEvent, Project

    if not task.user_id:
        return None
    if project_id_set:
        if project_id in (None, "", "null"):
            task.project = None
        else:
            project = Project.objects.filter(id=project_id, user_id=task.user_id).first()
            if not project:
                return "Project not found"
            task.project = project
    elif not task.project_id:
        name, _, _ = classify_tags(task.tags)
        if name:
            project, _created = project_for_name(Project, task.user_id, name, task.category)
            task.project = project
    if is_milestone is not None:
        task.is_milestone = bool(is_milestone)
    elif not task.is_milestone:
        _name, _event, milestone = classify_tags(task.tags)
        if milestone:
            task.is_milestone = True
    task.save()
    _name, is_event, _milestone = classify_tags(task.tags)
    if is_event and not CalendarEvent.objects.filter(source_task_id=task.id).exists():
        CalendarEvent.objects.create(
            user_id=task.user_id,
            title=task.title[:255],
            description=task.description or "",
            starts_at=task.due_date or task.created_at or timezone.now(),
            ends_at=None,
            category=_category(task.category),
            project_id=task.project_id,
            source_task_id=task.id,
        )
    return None
