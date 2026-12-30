from django.conf import settings
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone


class TaskCategory(models.TextChoices):
    WORK = 'WORK', 'Work'
    PERSONAL = 'PERSONAL', 'Personal'
    FINANCE = 'FINANCE', 'Finance'
    LEARNING = 'LEARNING', 'Learning'

class TaskPriority(models.TextChoices):
    HIGH = 'HIGH', 'High'
    MEDIUM = 'MEDIUM', 'Medium'
    LOW = 'LOW', 'Low'

class TaskStatus(models.TextChoices):
    TODO = 'TODO', 'Todo'
    IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
    DONE = 'DONE', 'Done'

class Task(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='tasks',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    category = models.CharField(max_length=50, choices=TaskCategory.choices, default=TaskCategory.PERSONAL)
    priority = models.CharField(max_length=20, choices=TaskPriority.choices, default=TaskPriority.MEDIUM)
    status = models.CharField(max_length=20, choices=TaskStatus.choices, default=TaskStatus.TODO)
    due_date = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    is_important = models.BooleanField(default=False)
    is_milestone = models.BooleanField(default=False)
    tags = models.JSONField(default=list, blank=True)
    project = models.ForeignKey(
        'Project',
        on_delete=models.SET_NULL,
        related_name='tasks',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_date', '-priority', '-created_at']
        indexes = [models.Index(fields=['user', 'status'])]

    def __str__(self):
        return self.title


class Project(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='projects',
    )
    name = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    category = models.CharField(max_length=50, choices=TaskCategory.choices, default=TaskCategory.WORK)
    deadline = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        constraints = [
            models.UniqueConstraint(
                Lower('name'),
                'user',
                name='uniq_project_user_name_ci',
            ),
        ]
        indexes = [models.Index(fields=['user', 'name'])]

    def __str__(self):
        return self.name


class CalendarEvent(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='calendar_events',
    )
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, default='')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    category = models.CharField(max_length=50, choices=TaskCategory.choices, default=TaskCategory.PERSONAL)
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        related_name='events',
        null=True,
        blank=True,
    )
    source_task = models.ForeignKey(
        Task,
        on_delete=models.SET_NULL,
        related_name='sourced_events',
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['starts_at', 'title']
        indexes = [models.Index(fields=['user', 'starts_at'])]

    def __str__(self):
        return self.title


class TransactionType(models.TextChoices):
    INCOME = 'INCOME', 'Income'
    EXPENSE = 'EXPENSE', 'Expense'
    DEBT_PAYMENT = 'DEBT_PAYMENT', 'Debt Payment'
    TRANSFER = 'TRANSFER', 'Transfer'

class Transaction(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='transactions',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=TransactionType.choices)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    category = models.CharField(max_length=100, default='OTHER')
    date = models.DateTimeField(default=timezone.now)
    is_recurring = models.BooleanField(default=False)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-date', '-created_at']
        indexes = [models.Index(fields=['user', 'date'])]

    def __str__(self):
        return f"{self.type}: {self.title} - {self.amount}"

class DebtType(models.TextChoices):
    OWED_BY_ME = 'OWED_BY_ME', 'Owed by Me'
    OWED_TO_ME = 'OWED_TO_ME', 'Owed to Me'

class DebtStatus(models.TextChoices):
    PENDING = 'PENDING', 'Pending'
    PARTIALLY_PAID = 'PARTIALLY_PAID', 'Partially Paid'
    SETTLED = 'SETTLED', 'Settled'

class Debt(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='debts',
        null=True,
        blank=True,
    )
    person_name = models.CharField(max_length=255)
    type = models.CharField(max_length=20, choices=DebtType.choices)
    total_amount = models.DecimalField(max_digits=12, decimal_places=2)
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    due_date = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=DebtStatus.choices, default=DebtStatus.PENDING)
    notes = models.TextField(blank=True, default='')
    repayments = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['due_date', '-created_at']
        indexes = [models.Index(fields=['user', 'status'])]

    def __str__(self):
        return f"{self.person_name} ({self.type}) - {self.total_amount}"


class Bill(models.Model):
    """Recurring plans like mobile recharge — remind before plan_days elapse."""
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='bills',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255)
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    category = models.CharField(max_length=50, default='MOBILE')
    recharge_date = models.DateField(default=timezone.localdate)
    plan_days = models.PositiveIntegerField(default=28)
    remind_days_before = models.PositiveIntegerField(default=3)
    notes = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['recharge_date', '-created_at']
        indexes = [models.Index(fields=['user', 'is_active'])]

    def __str__(self):
        return f"{self.title} ({self.plan_days}d)"

    @property
    def expires_on(self):
        from datetime import timedelta
        return self.recharge_date + timedelta(days=self.plan_days)

    @property
    def days_left(self):
        return (self.expires_on - timezone.localdate()).days

    @property
    def reminder_status(self):
        left = self.days_left
        if left < 0:
            return 'EXPIRED'
        if left <= self.remind_days_before:
            return 'ABOUT_TO_EXPIRE'
        return 'ACTIVE'

class Habit(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='habits',
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=255)
    category = models.CharField(max_length=50, default='ROUTINE')
    target_days_per_week = models.IntegerField(default=7)
    streak = models.IntegerField(default=0)
    completed_dates = models.JSONField(default=list, blank=True)
    icon = models.CharField(max_length=50, default='CheckCircle')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user'])]

    def __str__(self):
        return self.name

class LearningGoalStatus(models.TextChoices):
    IN_PROGRESS = 'IN_PROGRESS', 'In Progress'
    COMPLETED = 'COMPLETED', 'Completed'
    PAUSED = 'PAUSED', 'Paused'

class LearningGoal(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='learning_goals',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255)
    category = models.CharField(max_length=50, default='OTHER')
    platform_or_course = models.CharField(max_length=255, blank=True, default='')
    progress_percentage = models.IntegerField(default=0)
    status = models.CharField(max_length=20, choices=LearningGoalStatus.choices, default=LearningGoalStatus.IN_PROGRESS)
    weekly_target_hours = models.DecimalField(max_digits=6, decimal_places=1, default=5.0)
    logged_hours = models.DecimalField(max_digits=6, decimal_places=1, default=0.0)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-progress_percentage', '-created_at']
        indexes = [models.Index(fields=['user', 'status'])]

    def __str__(self):
        return self.title

class JobApplicationStatus(models.TextChoices):
    APPLIED = 'APPLIED', 'Applied'
    INTERVIEWING = 'INTERVIEWING', 'Interviewing'
    OFFER = 'OFFER', 'Offer'
    REJECTED = 'REJECTED', 'Rejected'

class JobApplication(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='job_applications',
        null=True,
        blank=True,
    )
    company = models.CharField(max_length=255)
    role = models.CharField(max_length=255)
    status = models.CharField(max_length=50, choices=JobApplicationStatus.choices, default=JobApplicationStatus.APPLIED)
    location = models.CharField(max_length=100, default='Remote')
    applied_date = models.DateTimeField(default=timezone.now)
    salary_estimate = models.CharField(max_length=100, blank=True, default='')
    notes = models.TextField(blank=True, default='')
    follow_up_date = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-applied_date', '-created_at']
        indexes = [models.Index(fields=['user', 'status'])]

    def __str__(self):
        return f"{self.company} - {self.role}"

class Note(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notes',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255)
    content = models.TextField(blank=True, default='')
    category = models.CharField(max_length=50, default='GENERAL')
    is_pinned = models.BooleanField(default=False)
    tags = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-is_pinned', '-created_at']
        indexes = [models.Index(fields=['user', 'is_pinned'])]

    def __str__(self):
        return self.title

class UserSettings(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='settings',
        null=True,
        blank=True,
    )
    user_name = models.CharField(max_length=100, default='Arjun')
    monthly_income = models.DecimalField(max_digits=12, decimal_places=2, default=15000)
    monthly_emi_commitment = models.DecimalField(max_digits=12, decimal_places=2, default=4500)
    savings_target = models.DecimalField(max_digits=12, decimal_places=2, default=1000)
    currency = models.CharField(max_length=10, default='₹')
    timezone = models.CharField(max_length=100, default='Asia/Kolkata')
    last_activity_at = models.DateTimeField(null=True, blank=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Settings for {self.user_name}"


class AssistantSourceType(models.TextChoices):
    TASK = 'TASK', 'Task'
    HABIT = 'HABIT', 'Habit'
    LEARNING = 'LEARNING', 'Learning'
    NOTE = 'NOTE', 'Note'
    KNOWLEDGE = 'KNOWLEDGE', 'Knowledge'
    PROFILE = 'PROFILE', 'Profile'
    MEMORY = 'MEMORY', 'Memory'
    SUMMARY = 'SUMMARY', 'Conversation Summary'
    JOURNAL = 'JOURNAL', 'Journal'
    LEARNING_NOTE = 'LEARNING_NOTE', 'Learning Note'


class AssistantMemory(models.Model):
    """Per-user long-term facts Niva should remember across chats."""

    CATEGORY_CHOICES = [
        ('profile', 'Profile'),
        ('goal', 'Goal'),
        ('active_context', 'Active Context'),
        ('preference', 'Preference'),
        ('episodic', 'Episodic'),
        ('routine', 'Routine'),
        ('temporary', 'Temporary'),
        ('learning', 'Learning'),
        ('general', 'General'),
    ]
    STATUS_CHOICES = [
        ('active', 'Active'),
        ('superseded', 'Superseded'),
        ('archived', 'Archived'),
    ]

    SOURCE_KIND_CHOICES = [
        ('user_explicit', 'User Explicit'),
        ('user_implied', 'User Implied'),
        ('tool_observed', 'Tool Observed'),
        ('reflection', 'Reflection'),
        ('connector', 'Connector'),
    ]
    SENSITIVITY_CHOICES = [
        ('normal', 'Normal'),
        ('private', 'Private'),
        ('restricted', 'Restricted'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='assistant_memories',
        null=True,
        blank=True,
    )
    title = models.CharField(max_length=255)
    content = models.TextField()
    tags = models.JSONField(default=list, blank=True)
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='general')
    key = models.CharField(max_length=150, blank=True, default='')
    confidence = models.FloatField(default=1.0)
    importance = models.IntegerField(default=5)
    explicit = models.BooleanField(default=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active')
    is_active = models.BooleanField(default=True)
    source_message = models.TextField(blank=True, default='')
    source_kind = models.CharField(max_length=24, choices=SOURCE_KIND_CHOICES, default='user_explicit')
    sensitivity = models.CharField(max_length=20, choices=SENSITIVITY_CHOICES, default='normal')
    evidence_ids = models.JSONField(default=list, blank=True)
    entities = models.ManyToManyField('NivaEntity', blank=True, related_name='memories')
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_to = models.DateTimeField(null=True, blank=True)
    last_accessed = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at', '-id']
        indexes = [
            models.Index(fields=['user', 'is_active']),
            models.Index(fields=['user', '-updated_at']),
            models.Index(fields=['user', 'key']),
            models.Index(fields=['user', 'category', 'status']),
        ]

    def __str__(self):
        return self.title


class AssistantChunk(models.Model):
    """RAG chunk with optional pgvector embedding (768 dims for text-embedding-004)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='assistant_chunks',
        null=True,
        blank=True,
    )
    source_type = models.CharField(max_length=20, choices=AssistantSourceType.choices)
    source_id = models.CharField(max_length=64, blank=True, default='')
    title = models.CharField(max_length=255, blank=True, default='')
    content = models.TextField()
    embedding = models.JSONField(default=list, blank=True)
    embedding_model = models.CharField(max_length=80, blank=True, default='')
    embedding_version = models.CharField(max_length=40, blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['source_type', 'source_id']),
            models.Index(fields=['user', 'source_type']),
        ]
        ordering = ['-updated_at']

    def __str__(self):
        return f"{self.source_type}:{self.title or self.source_id}"


class AssistantBrief(models.Model):
    """Cached daily briefing for Smrti popup."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='assistant_briefs',
        null=True,
        blank=True,
    )
    brief_date = models.DateField()
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'brief_date'],
                name='unique_assistant_brief_per_user_date',
            ),
        ]

    def __str__(self):
        return f"Smrti brief {self.brief_date}"


class NivaConversation(models.Model):
    """Chat thread for Niva v2 continuity."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_conversations',
    )
    title = models.CharField(max_length=255, blank=True, default='')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        indexes = [models.Index(fields=['user', '-updated_at'])]

    def __str__(self):
        return self.title or f"Conversation {self.id}"


class NivaConversationSummary(models.Model):
    conversation = models.OneToOneField(
        NivaConversation,
        on_delete=models.CASCADE,
        related_name='summary',
    )
    summary = models.TextField(blank=True, default='')
    short_summary = models.TextField(blank=True, default='')
    long_summary = models.TextField(blank=True, default='')
    current_topic = models.CharField(max_length=255, blank=True, default='')
    unresolved_items = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Summary for {self.conversation_id}"


class NivaDailyPlan(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_daily_plans',
    )
    plan_date = models.DateField()
    summary = models.TextField(blank=True, default='')
    focus_task_id = models.IntegerField(null=True, blank=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'plan_date'],
                name='unique_niva_daily_plan_per_user_date',
            ),
        ]
        ordering = ['-plan_date']

    def __str__(self):
        return f"Plan {self.plan_date}"


class NivaCompanionSettings(models.Model):
    REPLY_LANGUAGE_CHOICES = [
        ('auto', 'Auto (mirror user)'),
        ('en', 'English'),
        ('manglish', 'Manglish'),
    ]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_settings',
    )
    response_verbosity = models.CharField(max_length=20, default='normal')
    reply_language = models.CharField(
        max_length=20,
        choices=REPLY_LANGUAGE_CHOICES,
        default='auto',
    )
    morning_briefing_enabled = models.BooleanField(default=False)
    morning_briefing_time = models.TimeField(null=True, blank=True)
    evening_review_enabled = models.BooleanField(default=False)
    evening_review_time = models.TimeField(null=True, blank=True)
    weekly_review_enabled = models.BooleanField(default=False)
    weekly_review_weekday = models.IntegerField(default=6)  # Sunday
    quiet_hours_start = models.TimeField(null=True, blank=True)
    quiet_hours_end = models.TimeField(null=True, blank=True)
    learning_reminders = models.BooleanField(default=False)
    web_research_enabled = models.BooleanField(default=True)
    proactive_enabled = models.BooleanField(default=False)
    # Phase 14 — opt-in nudges (off by default)
    spend_alerts_enabled = models.BooleanField(default=False)
    overdue_nudge_enabled = models.BooleanField(default=False)
    last_overdue_nudge_on = models.DateField(null=True, blank=True)
    last_spend_alert_on = models.DateField(null=True, blank=True)
    last_weekly_review_on = models.DateField(null=True, blank=True)
    flags = models.JSONField(default=dict, blank=True)
    autonomy_settings = models.JSONField(default=dict, blank=True)
    wellbeing_awareness = models.BooleanField(default=True)
    avatar_prefs = models.JSONField(default=dict, blank=True)
    audio_reply_web = models.BooleanField(default=False)
    audio_reply_telegram = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Niva settings for user {self.user_id}"


class NivaSkillProgress(models.Model):
    LEVEL_CHOICES = [
        ('beginner', 'Beginner'),
        ('intermediate', 'Intermediate'),
        ('advanced', 'Advanced'),
    ]
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_skills',
    )
    skill = models.CharField(max_length=120)
    current_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default='beginner')
    target_level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default='intermediate')
    roadmap = models.JSONField(default=list, blank=True)
    completed_topics = models.JSONField(default=list, blank=True)
    weak_topics = models.JSONField(default=list, blank=True)
    last_practice_at = models.DateTimeField(null=True, blank=True)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'skill'],
                name='unique_niva_skill_per_user',
            ),
        ]
        ordering = ['skill']

    def __str__(self):
        return f"{self.skill} ({self.current_level})"


class NivaLearningSession(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_learning_sessions',
    )
    skill = models.ForeignKey(
        NivaSkillProgress,
        on_delete=models.CASCADE,
        related_name='sessions',
        null=True,
        blank=True,
    )
    topic = models.CharField(max_length=255)
    duration_minutes = models.IntegerField(default=25)
    score = models.FloatField(null=True, blank=True)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.topic} ({self.duration_minutes}m)"


class NivaResearchCache(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_research_cache',
        null=True,
        blank=True,
    )
    query_hash = models.CharField(max_length=64)
    query = models.CharField(max_length=500)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(fields=['query_hash', 'expires_at']),
            models.Index(fields=['user', '-created_at']),
        ]

    def __str__(self):
        return self.query[:80]


# --- Niva Intelligence Lab (v2.1 Sprint 1) — additive observability / eval ---


class NivaTrace(models.Model):
    """Optional per-turn trace for prod (flag) or eval runs."""

    SOURCE_CHOICES = [
        ('prod', 'Production'),
        ('eval', 'Evaluation'),
    ]

    request_id = models.CharField(max_length=64, db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='niva_traces',
    )
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, default='prod')
    message_preview = models.CharField(max_length=240, blank=True, default='')
    message_hash = models.CharField(max_length=64, blank=True, default='')
    primary_intent = models.CharField(max_length=64, blank=True, default='')
    intent_confidence = models.FloatField(null=True, blank=True)
    tools = models.JSONField(default=list, blank=True)
    response_type = models.CharField(max_length=64, blank=True, default='')
    conversation_id = models.IntegerField(null=True, blank=True)
    model_name = models.CharField(max_length=120, blank=True, default='')
    latency_ms = models.IntegerField(null=True, blank=True)
    llm_latency_ms = models.IntegerField(null=True, blank=True)
    tool_latency_ms = models.IntegerField(null=True, blank=True)
    memory_count = models.IntegerField(default=0)
    search_count = models.IntegerField(default=0)
    token_usage = models.JSONField(default=dict, blank=True)
    success = models.BooleanField(default=True)
    error_status = models.CharField(max_length=120, blank=True, default='')
    prompt_version = models.CharField(max_length=40, blank=True, default='v3.0')
    channel = models.CharField(max_length=24, blank=True, default='web')
    route_kind = models.CharField(max_length=24, blank=True, default='keyword')
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['source', '-created_at']),
            models.Index(fields=['primary_intent', '-created_at']),
            models.Index(fields=['user', '-created_at']),
        ]

    def __str__(self):
        return f"{self.request_id} {self.primary_intent}"


class NivaEvalSuite(models.Model):
    slug = models.SlugField(max_length=80, unique=True)
    name = models.CharField(max_length=160)
    version = models.CharField(max_length=40, default='1.0')
    description = models.TextField(blank=True, default='')
    scenario_count = models.IntegerField(default=0)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['slug']

    def __str__(self):
        return f"{self.slug}@{self.version}"


class NivaEvalScenario(models.Model):
    suite = models.ForeignKey(
        NivaEvalSuite,
        on_delete=models.CASCADE,
        related_name='scenarios',
    )
    scenario_id = models.CharField(max_length=32)
    category = models.CharField(max_length=40, db_index=True)
    title = models.CharField(max_length=255, blank=True, default='')
    input_text = models.TextField()
    history = models.JSONField(default=list, blank=True)
    fixtures = models.JSONField(default=dict, blank=True)
    expect = models.JSONField(default=dict, blank=True)
    weight = models.FloatField(default=1.0)
    tags = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['scenario_id']
        constraints = [
            models.UniqueConstraint(
                fields=['suite', 'scenario_id'],
                name='unique_niva_eval_scenario_per_suite',
            ),
        ]
        indexes = [
            models.Index(fields=['suite', 'category']),
        ]

    def __str__(self):
        return f"{self.scenario_id} ({self.category})"


class NivaEvalRun(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('running', 'Running'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ]

    suite = models.ForeignKey(
        NivaEvalSuite,
        on_delete=models.CASCADE,
        related_name='runs',
    )
    label = models.CharField(max_length=160, blank=True, default='')
    mode = models.CharField(max_length=20, default='intent')  # intent | full
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    aggregate = models.JSONField(default=dict, blank=True)
    meta = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='niva_eval_runs',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Run {self.id} {self.suite.slug} ({self.status})"


class NivaEvalResult(models.Model):
    run = models.ForeignKey(
        NivaEvalRun,
        on_delete=models.CASCADE,
        related_name='results',
    )
    scenario = models.ForeignKey(
        NivaEvalScenario,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='results',
    )
    scenario_key = models.CharField(max_length=32)
    category = models.CharField(max_length=40, blank=True, default='')
    passed = models.BooleanField(default=False)
    score = models.FloatField(default=0.0)
    weight = models.FloatField(default=1.0)
    metrics = models.JSONField(default=dict, blank=True)
    actual = models.JSONField(default=dict, blank=True)
    diffs = models.JSONField(default=list, blank=True)
    critical_fail = models.BooleanField(default=False)
    latency_ms = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['scenario_key']
        indexes = [
            models.Index(fields=['run', 'passed']),
            models.Index(fields=['run', 'category']),
        ]

    def __str__(self):
        return f"{self.scenario_key} {'PASS' if self.passed else 'FAIL'}"


class NivaMetricSnapshot(models.Model):
    suite = models.ForeignKey(
        NivaEvalSuite,
        on_delete=models.CASCADE,
        related_name='metric_snapshots',
        null=True,
        blank=True,
    )
    run = models.ForeignKey(
        NivaEvalRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='metric_snapshots',
    )
    metric = models.CharField(max_length=80)
    value = models.FloatField()
    payload = models.JSONField(default=dict, blank=True)
    captured_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-captured_at']
        indexes = [
            models.Index(fields=['metric', '-captured_at']),
        ]

    def __str__(self):
        return f"{self.metric}={self.value}"


# --- Niva v3 Phase 15: daily usage / cost tracking ---


class NivaUsageDaily(models.Model):
    """Per-user daily counters for chat, search, embeds, router calls."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_usage_daily',
    )
    day = models.DateField(db_index=True)
    chat_turns = models.PositiveIntegerField(default=0)
    search_calls = models.PositiveIntegerField(default=0)
    embed_calls = models.PositiveIntegerField(default=0)
    router_calls = models.PositiveIntegerField(default=0)
    approx_tokens = models.PositiveIntegerField(default=0)
    audio_seconds = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'day'],
                name='unique_niva_usage_per_user_day',
            ),
        ]
        ordering = ['-day']

    def __str__(self):
        return f"usage {self.user_id} {self.day}"


class NivaFlagOverride(models.Model):
    """Global runtime flag override; beats the environment without a restart."""

    name = models.CharField(max_length=64, unique=True)
    enabled = models.BooleanField(default=False)
    note = models.CharField(max_length=200, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.name}={'on' if self.enabled else 'off'}"


# --- Niva v3 Phase 8: Activity event log ---


class NivaActivityEvent(models.Model):
    """User-scoped audit of Dayflow actions for companion recall (not NivaTrace)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_activity_events',
    )
    kind = models.CharField(max_length=64)  # e.g. task.completed, transaction.created, digest.daily
    entity_type = models.CharField(max_length=40, blank=True, default='')
    entity_id = models.IntegerField(null=True, blank=True)
    summary = models.CharField(max_length=280)  # short English line
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', '-created_at']),
            models.Index(fields=['user', 'kind', '-created_at']),
            models.Index(fields=['user', 'entity_type', '-created_at']),
        ]

    def __str__(self):
        return f"{self.kind}: {self.summary[:60]}"


# --- Niva v4: insights, knowledge, feedback, pending clarifications ---


class NivaInsight(models.Model):
    """Behaviour / pattern insight computed from the user's own data (no LLM)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_insights',
    )
    kind = models.CharField(max_length=40, db_index=True)  # spend.rising, task.weekday, ...
    text = models.CharField(max_length=400)
    data = models.JSONField(default=dict, blank=True)
    importance = models.PositiveSmallIntegerField(default=5)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-importance', '-created_at']
        indexes = [models.Index(fields=['user', '-created_at'])]

    def __str__(self):
        return f"{self.kind}: {self.text[:60]}"


class NivaKnowledge(models.Model):
    """Short topic summaries Niva learned from the web (source always kept)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_knowledge',
    )
    topic = models.CharField(max_length=160)
    summary = models.TextField()
    source_url = models.CharField(max_length=500, blank=True, default='')
    source_title = models.CharField(max_length=200, blank=True, default='')
    embedding = models.JSONField(null=True, blank=True)
    fetched_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-fetched_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'topic'], name='unique_niva_knowledge_topic'
            ),
        ]

    def __str__(self):
        return self.topic


class NivaFeedback(models.Model):
    """Thumbs up/down on a reply, with an optional correction."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_feedback',
    )
    rating = models.SmallIntegerField()  # 1 = good, -1 = bad
    user_message = models.TextField(blank=True, default='')
    reply = models.TextField(blank=True, default='')
    correction = models.TextField(blank=True, default='')
    intent = models.CharField(max_length=60, blank=True, default='')
    reason_code = models.CharField(max_length=40, blank=True, default='')
    signal_kind = models.CharField(max_length=20, blank=True, default='explicit')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'rating', '-created_at'])]

    def __str__(self):
        return f"{self.rating:+d} {self.user_message[:40]}"


class NivaPendingAction(models.Model):
    """A half-finished request Niva is waiting on (e.g. task needs project/deadline)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_pending_actions',
    )
    kind = models.CharField(max_length=40)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'kind', '-created_at'])]

    def __str__(self):
        return f"{self.kind} for user {self.user_id}"


# --- Niva 3.0 (Jarvis) models across Phases 1-9 ---


class NivaEvent(models.Model):
    """Internal event bus persistence for decoupled triggers, reflection & audit."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_events',
    )
    type = models.CharField(max_length=64, db_index=True)
    payload = models.JSONField(default=dict, blank=True)
    processed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'type', '-created_at']),
            models.Index(fields=['user', 'processed']),
        ]

    def __str__(self):
        return f"{self.type} (user={self.user_id})"


class NivaFailedJob(models.Model):
    """Dead-letter queue record for Celery/background jobs that exhaust retries."""

    task_name = models.CharField(max_length=160)
    queue = models.CharField(max_length=40, default='default')
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='niva_failed_jobs',
    )
    args = models.JSONField(default=list, blank=True)
    kwargs = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default='')
    retries = models.PositiveSmallIntegerField(default=0)
    resolved = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['resolved', '-created_at'])]

    def __str__(self):
        return f"{self.task_name} ({'resolved' if self.resolved else 'failed'})"


class NivaEntity(models.Model):
    """Entity graph node: person, place, org, project, topic, asset."""

    KIND_CHOICES = [
        ('person', 'Person'),
        ('place', 'Place'),
        ('org', 'Organization'),
        ('project', 'Project'),
        ('topic', 'Topic'),
        ('asset', 'Asset'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_entities',
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default='topic')
    name = models.CharField(max_length=120)
    aliases = models.JSONField(default=list, blank=True)
    attributes = models.JSONField(default=dict, blank=True)
    importance = models.PositiveSmallIntegerField(default=5)
    sensitivity = models.CharField(max_length=20, default='normal')
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-importance', 'name']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'kind', 'name'],
                name='unique_niva_entity_per_user_kind_name',
            ),
        ]
        indexes = [models.Index(fields=['user', 'kind', 'is_active'])]

    def __str__(self):
        return f"{self.kind}:{self.name}"


class NivaRelation(models.Model):
    """Directed edge between two NivaEntity nodes."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_relations',
    )
    src = models.ForeignKey(
        NivaEntity,
        related_name='out_relations',
        on_delete=models.CASCADE,
    )
    dst = models.ForeignKey(
        NivaEntity,
        related_name='in_relations',
        on_delete=models.CASCADE,
    )
    relation = models.CharField(max_length=40)
    since = models.DateField(null=True, blank=True)
    confidence = models.FloatField(default=0.7)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['user', 'src', 'is_active']),
            models.Index(fields=['user', 'dst', 'is_active']),
        ]

    def __str__(self):
        return f"{self.src_id} -[{self.relation}]-> {self.dst_id}"


class NivaOpenLoop(models.Model):
    """Tracked promise, pending decision, or follow-up item."""

    KIND_CHOICES = [
        ('promise', 'Promise'),
        ('decision', 'Decision'),
        ('followup', 'Follow-up'),
    ]
    STATUS_CHOICES = [
        ('open', 'Open'),
        ('done', 'Done'),
        ('dismissed', 'Dismissed'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_open_loops',
    )
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default='promise')
    text = models.CharField(max_length=400)
    due_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open')
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['due_at', '-created_at']
        indexes = [models.Index(fields=['user', 'status', 'due_at'])]

    def __str__(self):
        return f"{self.kind}: {self.text[:60]}"


class NivaAgentRun(models.Model):
    """Execution record for a bounded multi-step agent loop."""

    STATUS_CHOICES = [
        ('running', 'Running'),
        ('paused', 'Paused'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
        ('failed', 'Failed'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_agent_runs',
    )
    goal = models.TextField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='running')
    stop_reason = models.CharField(max_length=40, blank=True, default='')
    steps_taken = models.PositiveSmallIntegerField(default=0)
    writes_taken = models.PositiveSmallIntegerField(default=0)
    tokens_used = models.PositiveIntegerField(default=0)
    elapsed_ms = models.PositiveIntegerField(default=0)
    cancel_requested = models.BooleanField(default=False)
    progress_events = models.JSONField(default=list, blank=True)
    channel = models.CharField(max_length=24, default='web')
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', '-created_at'])]

    def __str__(self):
        return f"AgentRun {self.id} ({self.status})"


class NivaAgentStep(models.Model):
    """Single step in a NivaAgentRun (stores redacted summary only)."""

    run = models.ForeignKey(
        NivaAgentRun,
        on_delete=models.CASCADE,
        related_name='steps',
    )
    index = models.PositiveSmallIntegerField()
    thought_summary = models.CharField(max_length=240, blank=True, default='')
    tool = models.CharField(max_length=64)
    args = models.JSONField(default=dict, blank=True)
    result_digest = models.CharField(max_length=400, blank=True, default='')
    ok = models.BooleanField(default=True)
    cost_tokens = models.PositiveIntegerField(default=0)
    elapsed_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['index']

    def __str__(self):
        return f"Run {self.run_id}#{self.index} {self.tool}"


class NivaAuditLog(models.Model):
    """Immutable-style action audit log with optional undo plan."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_audit_logs',
    )
    run = models.ForeignKey(
        NivaAgentRun,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='audit_logs',
    )
    tool = models.CharField(max_length=64)
    args_redacted = models.JSONField(default=dict, blank=True)
    result_summary = models.CharField(max_length=400, blank=True, default='')
    side_effects = models.JSONField(default=list, blank=True)
    undo_plan = models.JSONField(null=True, blank=True)
    undone = models.BooleanField(default=False)
    undone_at = models.DateTimeField(null=True, blank=True)
    channel = models.CharField(max_length=24, default='web')
    autonomy_level = models.PositiveSmallIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', '-created_at'])]

    def __str__(self):
        return f"{self.tool} (user={self.user_id})"


class NivaResearchReport(models.Model):
    """Structured multi-source research report."""

    DEPTH_CHOICES = [
        ('quick', 'Quick'),
        ('standard', 'Standard'),
        ('deep', 'Deep'),
    ]
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('running', 'Running'),
        ('completed', 'Completed'),
        ('failed', 'Failed'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_research_reports',
    )
    query = models.CharField(max_length=500)
    depth = models.CharField(max_length=16, choices=DEPTH_CHOICES, default='standard')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default='completed')
    overall_confidence = models.CharField(max_length=16, default='medium')
    sources_count = models.PositiveIntegerField(default=0)
    sections = models.JSONField(default=dict, blank=True)
    markdown = models.TextField(blank=True, default='')
    sources = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', '-created_at'])]

    def __str__(self):
        return f"[{self.depth}] {self.query[:60]}"


class NivaResearchClaim(models.Model):
    """Verified claim extracted from a fetched source for a research report."""

    report = models.ForeignKey(
        NivaResearchReport,
        on_delete=models.CASCADE,
        related_name='claims',
    )
    sub_question = models.CharField(max_length=300, blank=True, default='')
    claim = models.TextField()
    support_quote = models.TextField(blank=True, default='')
    page_url = models.CharField(max_length=500, blank=True, default='')
    domain = models.CharField(max_length=120, blank=True, default='')
    claim_type = models.CharField(max_length=20, default='fact')
    confidence = models.CharField(max_length=16, default='medium')
    verified = models.BooleanField(default=False)
    numbers = models.JSONField(default=list, blank=True)
    retrieved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return self.claim[:80]


class NivaWatch(models.Model):
    """Watched research topic re-evaluated on a schedule for material diffs."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_watches',
    )
    topic = models.CharField(max_length=300)
    frequency = models.CharField(max_length=20, default='weekly')  # daily | weekly
    change_threshold = models.FloatField(default=0.1)
    is_active = models.BooleanField(default=True)
    last_report = models.ForeignKey(
        NivaResearchReport,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_diff_summary = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', 'is_active'])]

    def __str__(self):
        return self.topic[:80]


class NivaDecision(models.Model):
    """Decision frame, scored options, chosen path, and follow-up outcome."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_decisions',
    )
    question = models.CharField(max_length=500)
    decision_type = models.CharField(max_length=40, default='general')
    frame = models.JSONField(default=dict, blank=True)
    options = models.JSONField(default=list, blank=True)
    recommended_option_id = models.CharField(max_length=64, blank=True, default='')
    chosen_option_id = models.CharField(max_length=64, blank=True, default='')
    rationale = models.TextField(blank=True, default='')
    outcome_notes = models.TextField(blank=True, default='')
    followup_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', '-created_at'])]

    def __str__(self):
        return self.question[:80]


class NivaNudge(models.Model):
    """Proactive nudge delivered or queued by the Phase 5 policy engine."""

    STATUS_CHOICES = [
        ('queued', 'Queued'),
        ('sent', 'Sent'),
        ('opened', 'Opened'),
        ('acted', 'Acted'),
        ('dismissed', 'Dismissed'),
        ('snoozed', 'Snoozed'),
        ('suppressed', 'Suppressed'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_nudges',
    )
    trigger_id = models.CharField(max_length=64, db_index=True)
    category = models.CharField(max_length=40, default='general')
    dedupe_key = models.CharField(max_length=160, blank=True, default='')
    priority = models.CharField(max_length=16, default='normal')  # low|normal|high|urgent
    title = models.CharField(max_length=200, blank=True, default='')
    body = models.TextField()
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='queued')
    suppression_reason = models.CharField(max_length=80, blank=True, default='')
    channel = models.CharField(max_length=24, default='in_app')
    feedback = models.CharField(max_length=24, blank=True, default='')
    sent_at = models.DateTimeField(null=True, blank=True)
    snooze_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', 'status', '-created_at']),
            models.Index(fields=['user', 'trigger_id', '-created_at']),
        ]

    def __str__(self):
        return f"{self.trigger_id} ({self.status})"


class NivaTriggerState(models.Model):
    """Per-user trigger preferences, learned priority weight & fatigue counters."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_trigger_states',
    )
    trigger_id = models.CharField(max_length=64)
    mode = models.CharField(max_length=20, default='on')  # on | off | digest
    weight = models.FloatField(default=1.0)
    too_often_count = models.PositiveSmallIntegerField(default=0)
    last_fired_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'trigger_id'],
                name='unique_niva_trigger_state_per_user',
            ),
        ]

    def __str__(self):
        return f"{self.trigger_id}:{self.mode}"


class NivaConnection(models.Model):
    """Encrypted OAuth/API connector registration per user."""

    STATUS_CHOICES = [
        ('active', 'Active'),
        ('expired', 'Expired'),
        ('revoked', 'Revoked'),
        ('error', 'Error'),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_connections',
    )
    provider = models.CharField(max_length=40)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active')
    scopes = models.JSONField(default=list, blank=True)
    mode = models.CharField(max_length=10, default='read')  # read | write
    token_ciphertext = models.BinaryField(blank=True, default=b'')
    key_id = models.CharField(max_length=40, blank=True, default='v1')
    token_expires_at = models.DateTimeField(null=True, blank=True)
    last_sync_at = models.DateTimeField(null=True, blank=True)
    sync_cursor = models.JSONField(default=dict, blank=True)
    last_error = models.CharField(max_length=240, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'provider'],
                name='unique_niva_connection_per_user_provider',
            ),
        ]

    def __str__(self):
        return f"{self.provider} ({self.status})"


class ExternalEvent(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='external_events',
    )
    provider = models.CharField(max_length=40)
    external_id = models.CharField(max_length=160)
    title = models.CharField(max_length=255)
    start_at = models.DateTimeField()
    end_at = models.DateTimeField()
    location = models.CharField(max_length=255, blank=True, default='')
    attendees_hint = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=24, default='confirmed')
    is_all_day = models.BooleanField(default=False)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['start_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'provider', 'external_id'],
                name='unique_external_event_per_user_provider',
            ),
        ]
        indexes = [models.Index(fields=['user', 'start_at', 'end_at'])]


class ExternalMessageDigest(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='external_message_digests',
    )
    provider = models.CharField(max_length=40, default='gmail')
    external_id = models.CharField(max_length=160)
    thread_id = models.CharField(max_length=160, blank=True, default='')
    sender_hint = models.CharField(max_length=160, blank=True, default='')
    subject = models.CharField(max_length=300, blank=True, default='')
    snippet = models.CharField(max_length=500, blank=True, default='')
    received_at = models.DateTimeField()
    labels = models.JSONField(default=list, blank=True)
    needs_reply = models.BooleanField(default=False)
    phishing_flag = models.BooleanField(default=False)

    class Meta:
        ordering = ['-received_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'provider', 'external_id'],
                name='unique_external_msg_per_user_provider',
            ),
        ]
        indexes = [models.Index(fields=['user', 'needs_reply', '-received_at'])]


class ExternalTransaction(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='external_transactions',
    )
    provider = models.CharField(max_length=40, default='bank_csv')
    external_id = models.CharField(max_length=160)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=10, default='INR')
    merchant = models.CharField(max_length=200, blank=True, default='')
    category_guess = models.CharField(max_length=40, blank=True, default='OTHER')
    tx_type = models.CharField(max_length=20, default='EXPENSE')
    posted_at = models.DateTimeField()

    class Meta:
        ordering = ['-posted_at']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'provider', 'external_id'],
                name='unique_external_tx_per_user_provider',
            ),
        ]


class HealthDaily(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='health_daily',
    )
    provider = models.CharField(max_length=40, default='health_connect')
    day = models.DateField()
    steps = models.PositiveIntegerField(default=0)
    sleep_minutes = models.PositiveIntegerField(default=0)
    hr_avg = models.PositiveSmallIntegerField(null=True, blank=True)
    workouts = models.JSONField(default=list, blank=True)
    sensitivity = models.CharField(max_length=20, default='restricted')

    class Meta:
        ordering = ['-day']
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'provider', 'day'],
                name='unique_health_daily_per_user_provider_day',
            ),
        ]


class ContactRef(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='contact_refs',
    )
    provider = models.CharField(max_length=40, default='contacts')
    external_id = models.CharField(max_length=160)
    name = models.CharField(max_length=160)
    aliases = models.JSONField(default=list, blank=True)
    birthday = models.DateField(null=True, blank=True)
    entity = models.ForeignKey(
        NivaEntity,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='contact_refs',
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'provider', 'external_id'],
                name='unique_contact_ref_per_user_provider',
            ),
        ]


class ChannelIdentity(models.Model):
    """Verified messaging channel link (Telegram, WhatsApp, Web Push)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='channel_identities',
    )
    channel = models.CharField(max_length=24)  # telegram | whatsapp | push
    external_id = models.CharField(max_length=160)
    display_hint = models.CharField(max_length=120, blank=True, default='')
    metadata = models.JSONField(default=dict, blank=True)
    is_active = models.BooleanField(default=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['channel', 'external_id'],
                name='unique_channel_external_identity',
            ),
        ]
        indexes = [models.Index(fields=['user', 'channel', 'is_active'])]


class NivaVoiceSession(models.Model):
    """Voice interaction state & transcript metadata (audio not stored by default)."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_voice_sessions',
    )
    channel = models.CharField(max_length=24, default='web_voice')
    language = models.CharField(max_length=20, default='en')
    transcript = models.TextField(blank=True, default='')
    stt_confidence = models.FloatField(default=1.0)
    pending_confirmation = models.BooleanField(default=False)
    reply_text = models.TextField(blank=True, default='')
    latency_ms = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class NivaPreferenceProfile(models.Model):
    """Structured preference weights learned gradually via EMA."""

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_preference_profile',
    )
    preferences = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Preferences for user {self.user_id}"


class NivaReflection(models.Model):
    """Weekly reflection summary of evidence-backed lessons & contradictions."""

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='niva_reflections',
    )
    period_start = models.DateField()
    period_end = models.DateField()
    lessons = models.JSONField(default=list, blank=True)
    contradictions = models.JSONField(default=list, blank=True)
    stale_memory_ids = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['user', '-created_at'])]
