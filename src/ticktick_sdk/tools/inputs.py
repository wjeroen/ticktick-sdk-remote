"""
Pydantic Input Models for TickTick SDK Tools.

This module defines all input validation models used by MCP tools.
Each model includes proper field constraints, descriptions, and examples.

=== Batch 2 Consolidation (v0.4.0) ===

This version introduces list-based mutations for batch operations:
- Every create/update/delete operation accepts a list of items
- A list of 1 = single operation, list of 50 = batch operation
- Consolidated tools: list_tasks absorbs completed/abandoned/deleted queries
- update_tasks includes column assignment (replaces move_task_to_column)
- update_tag includes label rename (replaces rename_tag)
- update_habit includes archived field (replaces archive/unarchive_habit)
"""

from __future__ import annotations

from datetime import date
from enum import Enum
from typing import Optional, List, Literal

from pydantic import BaseModel, Field, ConfigDict, field_validator

from ticktick_sdk.settings import get_settings


# The model reading these descriptions cannot see environment variables, so
# the first mention of TICKTICK_TIMEZONE in each description names its value.
# Descriptions are built when the server starts, and changing the variable on
# Railway restarts the server, so the value shown is always the one in use.
ZONE_LABEL = f"TICKTICK_TIMEZONE (now {get_settings().timezone})"


def name_the_zone(text: str) -> str:
    """Replace the first TICKTICK_TIMEZONE in ``text`` with ``ZONE_LABEL``."""
    return text.replace("TICKTICK_TIMEZONE", ZONE_LABEL, 1)


# How caller-supplied dates are read, and which day a task is on. Shared by
# every date field so the tool descriptions state one rule.
_CREATE_DATE_RULE = name_the_zone(
    "A plain date ('2026-09-11') means midnight of that day, which is what an "
    "all-day task needs. A date and time without an offset "
    "('2026-09-11T17:00:00') is read in time_zone if you pass one, otherwise "
    "in TICKTICK_TIMEZONE. A value with an offset "
    "('2026-09-11T17:00:00-07:00') is used exactly. When you set a date and "
    "no time_zone, the task gets TICKTICK_TIMEZONE."
)
_UPDATE_DATE_RULE = name_the_zone(
    "A plain date ('2026-09-11') means midnight of that day, which is what an "
    "all-day task needs. Dates and times without an offset are read in "
    "time_zone if you pass one. Otherwise all-day and floating tasks use "
    "their own zone (the TickTick app reads them in that zone), and other "
    "tasks use TICKTICK_TIMEZONE. A value with an offset is used exactly. An "
    "unreadable value is rejected."
)
_DAY_RULE = name_the_zone(
    "Today is the date in TICKTICK_TIMEZONE. A task counts on the day the "
    "TickTick app shows it: all-day tasks by their date in their own zone, "
    "timed tasks by TICKTICK_TIMEZONE."
)


class ResponseFormat(str, Enum):
    """Output format for tool responses."""

    MARKDOWN = "markdown"
    JSON = "json"


class StatisticsSection(str, Enum):
    """Which slice of productivity statistics to return."""

    ALL = "all"
    COMPLETIONS = "completions"
    SCORE = "score"
    POMODOROS = "pomodoros"


class TaskSort(str, Enum):
    """Sort order for task search/listing.

    The ``_desc``/``_asc`` suffix is the direction. Date sorts put tasks
    missing that date last in either direction. ``created_desc`` (newest
    first) is the search default because most lookups want the latest match.
    """

    CREATED_DESC = "created_desc"
    CREATED_ASC = "created_asc"
    MODIFIED_DESC = "modified_desc"
    MODIFIED_ASC = "modified_asc"
    DUE_DESC = "due_desc"
    DUE_ASC = "due_asc"
    PRIORITY_DESC = "priority_desc"
    TITLE_ASC = "title_asc"


class BaseMCPInput(BaseModel):
    """Base input model with common configuration."""

    model_config = ConfigDict(
        str_strip_whitespace=True,
        validate_assignment=True,
        extra="forbid",
    )


def _coerce_kind_to_list(v: object) -> object:
    """Accept either a single kind string or a list of them.

    Lets a caller pass ``kind='NOTE'`` or ``kind=['TEXT','CHECKLIST']``
    interchangeably. A lone string is wrapped into a one-element list before
    the per-item validation runs; anything else (a real list, or None) is
    passed through untouched so it validates normally.
    """
    if isinstance(v, str):
        return [v]
    return v


# =============================================================================
# Task Input Models - List-Based for Batch Operations
# =============================================================================


class TaskCreateItem(BaseModel):
    """Single task creation specification for batch operations."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    title: str = Field(
        ...,
        description="Task title (required)",
        min_length=1,
        max_length=500,
    )
    project_id: Optional[str] = Field(
        default=None,
        description="Project ID to create the task in. If not provided, uses inbox.",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    content: Optional[str] = Field(
        default=None,
        description="Task notes/content (supports markdown)",
        # Operator-chosen cap. TickTick's own limit is 164,130 chars, the
        # same for content and checklist descriptions (tested 2026-08-19).
        max_length=60000,
    )
    description: Optional[str] = Field(
        default=None,
        description="Checklist description",
        # Operator-chosen cap. TickTick's own limit is 164,130 chars, the
        # same for content and checklist descriptions (tested 2026-08-19).
        max_length=60000,
    )
    priority: Optional[str] = Field(
        default=None,
        description="Priority level: 'none' (0), 'low' (1), 'medium' (3), 'high' (5)",
        pattern=r"^(none|low|medium|high|0|1|3|5)$",
    )
    start_date: Optional[str] = Field(
        default=None,
        description="Start date. " + _CREATE_DATE_RULE,
    )
    due_date: Optional[str] = Field(
        default=None,
        description="Due date. " + _CREATE_DATE_RULE,
    )
    all_day: Optional[bool] = Field(
        default=None,
        description="Whether this is an all-day task (no specific time)",
    )
    time_zone: Optional[str] = Field(
        default=None,
        description="IANA timezone (e.g., 'America/New_York', 'UTC')",
    )
    tags: Optional[List[str]] = Field(
        default=None,
        description="List of tag names to apply (e.g., ['work', 'urgent'])",
        max_length=20,
    )
    reminders: Optional[List[str]] = Field(
        default=None,
        description="Reminder triggers in iCal format (e.g., 'TRIGGER:-PT30M' for 30 min before)",
        max_length=10,
    )
    recurrence: Optional[str] = Field(
        default=None,
        description="Recurrence rule in RRULE format (e.g., 'RRULE:FREQ=DAILY;INTERVAL=1'). Requires start_date.",
    )
    parent_id: Optional[str] = Field(
        default=None,
        description="Parent task ID to make this a subtask. The SDK handles parent assignment after creation.",
        pattern=r"^[a-f0-9]{24}$",
    )
    kind: Optional[str] = Field(
        default=None,
        description=(
            "Task type/kind: 'TEXT' (standard task, default), 'NOTE' (note), "
            "'CHECKLIST' (checklist with items). Must be uppercase."
        ),
        pattern=r"^(TEXT|NOTE|CHECKLIST)$",
    )

    @field_validator("priority")
    @classmethod
    def normalize_priority(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        return v.lower()


class CreateTasksInput(BaseMCPInput):
    """Create one or more tasks."""

    tasks: List[TaskCreateItem] = Field(
        ...,
        description="Tasks to create (1-50). Each task requires at least a title.",
        min_length=1,
        max_length=50,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format: 'markdown' for human-readable, 'json' for machine-readable",
    )


class TaskUpdateItem(BaseModel):
    """Single task update specification for batch operations."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    task_id: str = Field(
        ...,
        description="Task identifier to update (required)",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: str = Field(
        ...,
        description="Project ID the task belongs to (required)",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    title: Optional[str] = Field(
        default=None,
        description="New task title",
        min_length=1,
        max_length=500,
    )
    content: Optional[str] = Field(
        default=None,
        description="New task content",
        # Operator-chosen cap. TickTick's own limit is 164,130 chars, the
        # same for content and checklist descriptions (tested 2026-08-19).
        max_length=60000,
    )
    description: Optional[str] = Field(
        default=None,
        description="New checklist description",
        # Operator-chosen cap. TickTick's own limit is 164,130 chars, the
        # same for content and checklist descriptions (tested 2026-08-19).
        max_length=60000,
    )
    priority: Optional[str] = Field(
        default=None,
        description="New priority: 'none', 'low', 'medium', 'high'",
        pattern=r"^(none|low|medium|high|0|1|3|5)$",
    )
    start_date: Optional[str] = Field(
        default=None,
        description=(
            "New start date. " + _UPDATE_DATE_RULE
            + " To remove the dates, use clear_dates instead."
        ),
    )
    due_date: Optional[str] = Field(
        default=None,
        description=(
            "New due date. " + _UPDATE_DATE_RULE
            + " To remove the dates, use clear_dates instead."
        ),
    )
    clear_dates: Optional[bool] = Field(
        default=None,
        description=(
            "true removes the task's start and due date, like Clear in the "
            "app's date picker. TickTick then drops the task's reminders "
            "itself. A repeat rule needs a date, so a repeating task also "
            "loses its repeat rule, and the response says so. Do not combine "
            "with start_date, due_date or recurrence."
        ),
    )
    all_day: Optional[bool] = Field(
        default=None,
        description="All-day flag",
    )
    time_zone: Optional[str] = Field(
        default=None,
        description="New timezone",
    )
    tags: Optional[List[str]] = Field(
        default=None,
        description=(
            "The task's complete new tag list. Replaces all current tags: a tag "
            "left out of this list is removed from the task. To add or remove "
            "single tags, use add_tags or remove_tags."
        ),
        max_length=20,
    )
    add_tags: Optional[List[str]] = Field(
        default=None,
        description=(
            "Tags to add to the task. Its other tags stay. A tag it already has "
            "is skipped. Do not combine with tags."
        ),
        max_length=20,
    )
    remove_tags: Optional[List[str]] = Field(
        default=None,
        description=(
            "Tags to remove from the task. Its other tags stay. A tag it does "
            "not have is skipped. Do not combine with tags."
        ),
        max_length=20,
    )
    recurrence: Optional[str] = Field(
        default=None,
        description="New recurrence rule in RRULE format",
    )
    reminders: Optional[List[str]] = Field(
        default=None,
        description=(
            "New reminders in iCal trigger format, replacing the current ones "
            "(e.g., ['TRIGGER:-PT30M'] for 30 min before, 'TRIGGER:PT0S' for "
            "at the time). [] removes all reminders."
        ),
        max_length=10,
    )
    # Column assignment (absorbs move_task_to_column)
    column_id: Optional[str] = Field(
        default=None,
        description="Kanban column ID to assign task to. Use empty string '' to remove from column.",
    )
    kind: Optional[str] = Field(
        default=None,
        description=(
            "Task type/kind: 'TEXT', 'NOTE', or 'CHECKLIST'. "
            "Changing kind may affect task behavior."
        ),
        pattern=r"^(TEXT|NOTE|CHECKLIST)$",
    )


class UpdateTasksInput(BaseMCPInput):
    """Update one or more tasks."""

    tasks: List[TaskUpdateItem] = Field(
        ...,
        description="Tasks to update (1-100). Each requires task_id and project_id.",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TaskIdentifier(BaseModel):
    """Task identifier for operations requiring task_id and project_id."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    task_id: str = Field(
        ...,
        description="Task identifier",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: str = Field(
        ...,
        description="Project ID the task belongs to",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )


class CompleteTasksInput(BaseMCPInput):
    """Complete one or more tasks."""

    tasks: List[TaskIdentifier] = Field(
        ...,
        description="Tasks to mark as completed (1-100)",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class AbandonTasksInput(BaseMCPInput):
    """Abandon ("won't do") one or more tasks."""

    tasks: List[TaskIdentifier] = Field(
        ...,
        description="Tasks to mark as abandoned (1-100)",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class ReopenTasksInput(BaseMCPInput):
    """Reopen one or more completed or abandoned tasks."""

    tasks: List[TaskIdentifier] = Field(
        ...,
        description="Completed or abandoned tasks to make active again (1-100)",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class DeleteTasksInput(BaseMCPInput):
    """Delete one or more tasks (moves to trash)."""

    tasks: List[TaskIdentifier] = Field(
        ...,
        description="Tasks to delete (1-100)",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TaskMoveItem(BaseModel):
    """Single task move specification for batch operations."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    task_id: str = Field(
        ...,
        description="Task identifier to move",
        pattern=r"^[a-f0-9]{24}$",
    )
    from_project_id: str = Field(
        ...,
        description="Source project ID",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    to_project_id: str = Field(
        ...,
        description="Destination project ID",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )


class MoveTasksInput(BaseMCPInput):
    """Move one or more tasks between projects."""

    moves: List[TaskMoveItem] = Field(
        ...,
        description="Move operations (1-100)",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TaskParentItem(BaseModel):
    """Single parent assignment specification for batch operations."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    task_id: str = Field(
        ...,
        description="Task identifier to make a subtask",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: str = Field(
        ...,
        description="Project ID containing both tasks",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    parent_id: str = Field(
        ...,
        description="Parent task identifier",
        pattern=r"^[a-f0-9]{24}$",
    )


class SetTaskParentsInput(BaseMCPInput):
    """Make one or more tasks into subtasks of other tasks."""

    tasks: List[TaskParentItem] = Field(
        ...,
        description="Parent assignments (1-50)",
        min_length=1,
        max_length=50,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TaskUnparentItem(BaseModel):
    """Single unparent specification for batch operations."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    task_id: str = Field(
        ...,
        description="Task identifier to unparent",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: str = Field(
        ...,
        description="Project ID containing the task",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )


class UnparentTasksInput(BaseMCPInput):
    """Remove one or more tasks from their parent (make top-level)."""

    tasks: List[TaskUnparentItem] = Field(
        ...,
        description="Tasks to unparent (1-50)",
        min_length=1,
        max_length=50,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TaskPinItem(BaseModel):
    """Single pin/unpin specification for batch operations."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    task_id: str = Field(
        ...,
        description="Task identifier to pin/unpin",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: str = Field(
        ...,
        description="Project ID the task belongs to",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    pin: bool = Field(
        default=True,
        description="True to pin the task, False to unpin it",
    )


class PinTasksInput(BaseMCPInput):
    """Pin or unpin one or more tasks."""

    tasks: List[TaskPinItem] = Field(
        ...,
        description="Pin operations (1-50)",
        min_length=1,
        max_length=50,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TaskGetInput(BaseMCPInput):
    """Input for getting a task by ID."""

    task_id: str = Field(
        ...,
        description="Task identifier (24-character hex string)",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: Optional[str] = Field(
        default=None,
        description="Project ID (required for V1 API fallback)",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TaskListInput(BaseMCPInput):
    """
    List tasks with flexible filtering.

    This unified tool handles all task listing scenarios:
    - Active tasks (default)
    - Completed tasks (requires from_date/to_date or days)
    - Abandoned tasks (requires from_date/to_date or days)
    - Deleted/trashed tasks
    """

    # Status filter (absorbs completed/abandoned/deleted tools)
    status: Literal["active", "completed", "abandoned", "deleted"] = Field(
        default="active",
        description=(
            "Task status filter:\n"
            "- 'active': Current/pending tasks (default)\n"
            "- 'completed': Completed tasks (use days or from_date/to_date)\n"
            "- 'abandoned': Abandoned/won't-do tasks (use days or from_date/to_date)\n"
            "- 'deleted': Tasks in the trash/bin (deleted but recoverable). This "
            "is the ONLY way to see trashed tasks. They never appear under "
            "'active' or in ticktick_search_tasks. Trashed tasks come back with "
            "in_trash: true."
        ),
    )
    # Existing filters
    project_id: Optional[str] = Field(
        default=None,
        description=(
            "Filter by project ID. Works with every status "
            "(active/completed/abandoned/deleted)."
        ),
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    column_id: Optional[str] = Field(
        default=None,
        description=(
            "Filter by kanban column ID. "
            "Use with project_id for best results. "
            "Only applies to 'active' status."
        ),
        pattern=r"^[a-f0-9]{24}$",
    )
    tag: Optional[str] = Field(
        default=None,
        description="Filter by tag name. Works with every status.",
    )
    priority: Optional[str] = Field(
        default=None,
        description=(
            "Filter by priority: 'none', 'low', 'medium', 'high'. "
            "Works with every status."
        ),
        pattern=r"^(none|low|medium|high)$",
    )
    kind: Optional[List[Literal["TEXT", "NOTE", "CHECKLIST"]]] = Field(
        default=None,
        description=(
            "Only return tasks of these kinds. One or more of 'TEXT' (standard "
            "task), 'NOTE', 'CHECKLIST'. Pass a list to include several, e.g. "
            "['TEXT','CHECKLIST'] to exclude notes. A single string like 'NOTE' "
            "also works. Applies to every status (active/completed/abandoned/"
            "deleted)."
        ),
    )
    due_today: Optional[bool] = Field(
        default=None,
        description="Only tasks due today (active status). " + _DAY_RULE,
    )
    overdue: Optional[bool] = Field(
        default=None,
        description="Only tasks due before today (active status). " + _DAY_RULE,
    )
    due_before: Optional[str] = Field(
        default=None,
        description="Show active tasks due on or before this date (YYYY-MM-DD). Example: '2026-03-16' shows everything due up to and including March 16. " + _DAY_RULE,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    due_after: Optional[str] = Field(
        default=None,
        description="Show active tasks due on or after this date (YYYY-MM-DD). Example: '2026-03-16' shows everything due from March 16 onwards. Combine with due_before for a range (e.g. due_after='2026-03-16' + due_before='2026-03-20' = tasks due March 16-20 inclusive). " + _DAY_RULE,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    has_due_date: Optional[bool] = Field(
        default=None,
        description="If true, only return active tasks that have a due date set. If false, only return active tasks WITHOUT a due date (useful for finding ad-hoc tasks that need scheduling). Omit for no filtering.",
    )
    # Date range (for completed/abandoned status)
    from_date: Optional[str] = Field(
        default=None,
        description=name_the_zone("Start date for completed/abandoned queries (YYYY-MM-DD), inclusive, treated as 00:00 in TICKTICK_TIMEZONE. Must be paired with to_date. Providing only one is ignored. Overrides 'days' when both are set."),
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    to_date: Optional[str] = Field(
        default=None,
        description=name_the_zone("End date for completed/abandoned queries (YYYY-MM-DD), inclusive, treated as 23:59:59 in TICKTICK_TIMEZONE. Must be paired with from_date."),
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    days: int = Field(
        default=7,
        description="Number of days to look back for completed/abandoned queries (if from_date/to_date not specified)",
        ge=1,
        le=90,
    )
    # Sorting
    sort: Optional[TaskSort] = Field(
        default=None,
        description=(
            "Optional explicit sort order. When omitted, the natural order for "
            "the status is used (active: due date ascending, undated last; "
            "completed/abandoned: most recently completed first; deleted: most "
            "recently modified first, so recent deletions come first). "
            "Options: created_desc, created_asc, modified_desc, modified_asc, "
            "due_desc, due_asc, priority_desc, title_asc."
        ),
    )
    # Pagination
    limit: int = Field(
        default=50,
        description=(
            "Maximum tasks per page. The response also respects a hard size "
            "budget, so a page may contain fewer than 'limit'; when more match, "
            "'next_offset' (JSON) or a markdown footer signals there is another "
            "page. 'total' always reports the true count regardless of 'limit' "
            "(for completed/abandoned/deleted, the count inside the window of "
            "recent tasks described in the tool description)."
        ),
        ge=1,
        le=500,
    )
    offset: int = Field(
        default=0,
        description="Zero-based offset into the filtered task list. The response includes 'next_offset' (or a footer in markdown) when more tasks remain. Call again with that value to fetch the next page.",
        ge=0,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )

    @field_validator("kind", mode="before")
    @classmethod
    def _normalize_kind(cls, v: object) -> object:
        return _coerce_kind_to_list(v)


class SearchInput(BaseMCPInput):
    """Search active tasks by text and/or structured filters.

    Matches a case-insensitive substring against task titles and content, and
    can be narrowed by project, kind, tag, priority, and due/created date
    ranges. Results default to newest-first (``created_desc``). The text
    ``query`` is optional: omit it to do a pure filter lookup, e.g. "the latest
    NOTE in project X" via ``project_id`` + ``kind='NOTE'`` + ``limit=1``.

    Scope note: this searches *active* tasks only (not completed, abandoned, or
    trashed). Use ``ticktick_list_tasks`` with a status filter for those.
    """

    query: Optional[str] = Field(
        default=None,
        description=(
            "Text to match against task titles and content (case-insensitive "
            "substring). Optional, omit to filter without a text query."
        ),
        max_length=200,
    )
    project_id: Optional[str] = Field(
        default=None,
        description="Only return tasks in this project.",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    kind: Optional[List[Literal["TEXT", "NOTE", "CHECKLIST"]]] = Field(
        default=None,
        description=(
            "Only return tasks of these kinds. One or more of 'TEXT', 'NOTE', "
            "'CHECKLIST'. Pass a list to include several, e.g. "
            "['TEXT','CHECKLIST'] to exclude notes. A single string like 'NOTE' "
            "also works."
        ),
    )
    tag: Optional[str] = Field(
        default=None,
        description="Only return tasks carrying this tag (case-insensitive).",
    )
    priority: Optional[str] = Field(
        default=None,
        description="Only return tasks with this priority: 'none', 'low', 'medium', 'high'.",
        pattern=r"^(none|low|medium|high)$",
    )
    due_before: Optional[str] = Field(
        default=None,
        description="Only tasks due on or before this date (YYYY-MM-DD). " + _DAY_RULE,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    due_after: Optional[str] = Field(
        default=None,
        description="Only tasks due on or after this date (YYYY-MM-DD). " + _DAY_RULE,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    created_before: Optional[str] = Field(
        default=None,
        description=name_the_zone("Only tasks created on or before this date (YYYY-MM-DD), in TICKTICK_TIMEZONE."),
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    created_after: Optional[str] = Field(
        default=None,
        description=name_the_zone("Only tasks created on or after this date (YYYY-MM-DD), in TICKTICK_TIMEZONE."),
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    sort: TaskSort = Field(
        default=TaskSort.CREATED_DESC,
        description=(
            "Result order, default 'created_desc' (newest first). Options: "
            "created_desc, created_asc, modified_desc, modified_asc, due_desc, "
            "due_asc, priority_desc, title_asc."
        ),
    )
    limit: int = Field(
        default=20,
        description=(
            "Maximum tasks per page. The response also respects a hard size "
            "budget, so a page may contain fewer than 'limit'; when more match, "
            "'next_offset' is set (or a markdown footer is shown), call again "
            "with it to fetch the next page. 'total' always reports the true "
            "match count regardless of 'limit'."
        ),
        ge=1,
        # 500 matches list_tasks. It was 100, which rejected routines that
        # pass a uniform limit=200 to both tools.
        le=500,
    )
    offset: int = Field(
        default=0,
        description="Zero-based offset into the result list. Pass the previous response's 'next_offset' to continue.",
        ge=0,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )

    @field_validator("kind", mode="before")
    @classmethod
    def _normalize_kind(cls, v: object) -> object:
        return _coerce_kind_to_list(v)

    @field_validator("query")
    @classmethod
    def validate_query(cls, v: Optional[str]) -> Optional[str]:
        # Treat empty/whitespace-only as "no text filter" (not an error), so a
        # pure filter + sort lookup is allowed.
        if v is None:
            return None
        v = v.strip()
        return v or None


# =============================================================================
# Project Input Models
# =============================================================================


class ProjectCreateInput(BaseMCPInput):
    """Input for creating a project."""

    name: str = Field(
        ...,
        description="Project name (e.g., 'Work', 'Personal', 'Shopping')",
        min_length=1,
        max_length=100,
    )
    color: Optional[str] = Field(
        default=None,
        description="Hex color code (e.g., '#F18181', '#86BB6D')",
        pattern=r"^#[0-9A-Fa-f]{6}$",
    )
    kind: Optional[str] = Field(
        default="TASK",
        description="Project type: 'TASK' for tasks, 'NOTE' for notes",
        pattern=r"^(TASK|NOTE)$",
    )
    view_mode: Optional[str] = Field(
        default="list",
        description="View mode: 'list', 'kanban', 'timeline'",
        pattern=r"^(list|kanban|timeline)$",
    )
    folder_id: Optional[str] = Field(
        default=None,
        description="Parent folder ID to place project in",
        pattern=r"^[a-f0-9]{24}$",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class ProjectGetInput(BaseMCPInput):
    """Input for getting a project."""

    project_id: str = Field(
        ...,
        description="Project identifier",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    include_tasks: bool = Field(
        default=False,
        description="Whether to include tasks in the response",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class ProjectDeleteInput(BaseMCPInput):
    """Input for deleting a project."""

    project_id: str = Field(
        ...,
        description="Project identifier to delete",
        pattern=r"^[a-f0-9]{24}$",
    )


class ProjectUpdateInput(BaseMCPInput):
    """Input for updating a project."""

    project_id: str = Field(
        ...,
        description="Project identifier to update",
        pattern=r"^[a-f0-9]{24}$",
    )
    name: Optional[str] = Field(
        default=None,
        description="New project name",
        min_length=1,
        max_length=100,
    )
    color: Optional[str] = Field(
        default=None,
        description="New hex color code (e.g., '#F18181')",
        pattern=r"^#[0-9A-Fa-f]{6}$",
    )
    folder_id: Optional[str] = Field(
        default=None,
        description="New folder ID (use 'NONE' to remove from folder)",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


# =============================================================================
# Folder Input Models
# =============================================================================


class FolderCreateInput(BaseMCPInput):
    """Input for creating a folder (project group)."""

    name: str = Field(
        ...,
        description="Folder name",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class FolderDeleteInput(BaseMCPInput):
    """Input for deleting a folder."""

    folder_id: str = Field(
        ...,
        description="Folder identifier to delete",
        pattern=r"^[a-f0-9]{24}$",
    )


class FolderRenameInput(BaseMCPInput):
    """Input for renaming a folder (project group)."""

    folder_id: str = Field(
        ...,
        description="Folder identifier to rename",
        pattern=r"^[a-f0-9]{24}$",
    )
    name: str = Field(
        ...,
        description="New folder name",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


# =============================================================================
# Column Input Models (Kanban)
# =============================================================================


class ColumnListInput(BaseMCPInput):
    """Input for listing kanban columns."""

    project_id: str = Field(
        ...,
        description="Project ID to get columns for (must be a kanban-view project)",
        pattern=r"^(inbox\d+|[a-f0-9]{24})$",
    )
    offset: int = Field(
        default=0,
        description="Zero-based offset for paging. Response includes 'next_offset' when more columns remain.",
        ge=0,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class ColumnCreateInput(BaseMCPInput):
    """Input for creating a kanban column."""

    project_id: str = Field(
        ...,
        description="Project ID to create column in",
        pattern=r"^[a-f0-9]{24}$",
    )
    name: str = Field(
        ...,
        description="Column name (e.g., 'To Do', 'In Progress', 'Done')",
        min_length=1,
        max_length=100,
    )
    sort_order: Optional[int] = Field(
        default=None,
        description="Display order (lower numbers appear first)",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class ColumnUpdateInput(BaseMCPInput):
    """Input for updating a kanban column."""

    column_id: str = Field(
        ...,
        description="Column identifier to update",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: str = Field(
        ...,
        description="Project ID the column belongs to",
        pattern=r"^[a-f0-9]{24}$",
    )
    name: Optional[str] = Field(
        default=None,
        description="New column name",
        min_length=1,
        max_length=100,
    )
    sort_order: Optional[int] = Field(
        default=None,
        description="New display order",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class ColumnDeleteInput(BaseMCPInput):
    """Input for deleting a kanban column."""

    column_id: str = Field(
        ...,
        description="Column identifier to delete",
        pattern=r"^[a-f0-9]{24}$",
    )
    project_id: str = Field(
        ...,
        description="Project ID the column belongs to",
        pattern=r"^[a-f0-9]{24}$",
    )


# =============================================================================
# Tag Input Models
# =============================================================================


class TagCreateInput(BaseMCPInput):
    """Input for creating a tag."""

    name: str = Field(
        ...,
        description="Tag name/label (e.g., 'work', 'personal', 'urgent')",
        min_length=1,
        max_length=50,
    )
    color: Optional[str] = Field(
        default=None,
        description="Hex color code (e.g., '#F18181')",
        pattern=r"^#[0-9A-Fa-f]{6}$",
    )
    parent: Optional[str] = Field(
        default=None,
        description="Parent tag name for nesting",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class TagDeleteInput(BaseMCPInput):
    """Input for deleting a tag."""

    name: str = Field(
        ...,
        description="Tag name to delete (lowercase identifier)",
        min_length=1,
        max_length=50,
    )


class TagMergeInput(BaseMCPInput):
    """Input for merging tags."""

    source: str = Field(
        ...,
        description="Tag to merge from (will be deleted)",
        min_length=1,
        max_length=50,
    )
    target: str = Field(
        ...,
        description="Tag to merge into (will remain)",
        min_length=1,
        max_length=50,
    )


class TagUpdateInput(BaseMCPInput):
    """
    Update a tag's properties.

    This tool handles color, parent, and rename (label) operations.
    If label is provided, the tag is renamed first, then other updates are applied.
    """

    name: str = Field(
        ...,
        description="Current tag name (lowercase identifier) to update",
        min_length=1,
        max_length=50,
    )
    color: Optional[str] = Field(
        default=None,
        description="New hex color code (e.g., '#F18181')",
        pattern=r"^#[0-9A-Fa-f]{6}$",
    )
    parent: Optional[str] = Field(
        default=None,
        description="New parent tag name (or empty string to remove parent)",
    )
    # NEW: Label/rename (absorbs rename_tag tool)
    label: Optional[str] = Field(
        default=None,
        description="New display label to rename the tag to",
        min_length=1,
        max_length=50,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


# =============================================================================
# Focus/Pomodoro Input Models
# =============================================================================


class FocusStatsInput(BaseMCPInput):
    """Input for focus/pomodoro statistics."""

    start_date: Optional[str] = Field(
        default=None,
        description="Start date in YYYY-MM-DD format",
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    end_date: Optional[str] = Field(
        default=None,
        description="End date in YYYY-MM-DD format",
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )
    days: int = Field(
        default=30,
        description="Number of days to look back (if dates not specified)",
        ge=1,
        le=365,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


# =============================================================================
# Habit Input Models
# =============================================================================


class HabitListInput(BaseMCPInput):
    """Input for listing all habits."""

    include_archived: bool = Field(
        default=False,
        description="Include archived habits in the list",
    )
    offset: int = Field(
        default=0,
        description="Zero-based offset for paging. Response includes 'next_offset' when more habits remain.",
        ge=0,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class HabitGetInput(BaseMCPInput):
    """Input for getting a specific habit."""

    habit_id: str = Field(
        ...,
        description="Habit ID (24-character hex string)",
        pattern=r"^[a-f0-9]{24}$",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class HabitCreateInput(BaseMCPInput):
    """Input for creating a new habit."""

    name: str = Field(
        ...,
        description="Habit name (e.g., 'Exercise', 'Read 30 minutes')",
        min_length=1,
        max_length=100,
    )
    habit_type: str = Field(
        default="Boolean",
        description="Habit type: 'Boolean' for yes/no, 'Real' for numeric counter",
        pattern=r"^(Boolean|Real)$",
    )
    goal: float = Field(
        default=1.0,
        description="Target goal value (1.0 for boolean, custom for numeric)",
        ge=0.1,
        le=10000,
    )
    step: float = Field(
        default=1.0,
        description="Increment step for numeric habits (e.g., 1.0 for +1 button)",
        ge=0.1,
        le=1000,
    )
    unit: str = Field(
        default="Count",
        description="Unit of measurement (e.g., 'Count', 'Minutes', 'Pages')",
        max_length=20,
    )
    color: Optional[str] = Field(
        default=None,
        description="Hex color code (e.g., '#97E38B'). Defaults to green.",
        pattern=r"^#[0-9A-Fa-f]{6}$",
    )
    section_id: Optional[str] = Field(
        default=None,
        description="Time-of-day section ID (_morning, _afternoon, _night). Get from ticktick_habit_sections.",
        pattern=r"^[a-f0-9]{24}$",
    )
    repeat_rule: str = Field(
        default="RRULE:FREQ=WEEKLY;BYDAY=SU,MO,TU,WE,TH,FR,SA",
        description="RRULE recurrence pattern. Daily: 'RRULE:FREQ=WEEKLY;BYDAY=SU,MO,TU,WE,TH,FR,SA'. 5x/week: 'RRULE:FREQ=WEEKLY;TT_TIMES=5'",
    )
    reminders: Optional[List[str]] = Field(
        default=None,
        description="List of reminder times in HH:MM format (e.g., ['09:00', '21:00'])",
        max_length=5,
    )
    target_days: int = Field(
        default=0,
        description="Goal in days (e.g., 100 for '100-day challenge'). 0 = no target.",
        ge=0,
        le=1000,
    )
    encouragement: str = Field(
        default="",
        description="Motivational message to display",
        max_length=200,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )

    @field_validator("reminders")
    @classmethod
    def validate_reminders(cls, v: Optional[List[str]]) -> Optional[List[str]]:
        if v is None:
            return v
        import re
        time_pattern = re.compile(r"^([01]?[0-9]|2[0-3]):[0-5][0-9]$")
        for reminder in v:
            if not time_pattern.match(reminder):
                raise ValueError(f"Invalid time format: {reminder}. Use HH:MM format.")
        return v


class HabitUpdateInput(BaseMCPInput):
    """
    Update a habit's properties.

    This tool handles all habit updates including archive/unarchive.
    Set archived=true to archive, archived=false to unarchive.
    """

    habit_id: str = Field(
        ...,
        description="Habit ID to update",
        pattern=r"^[a-f0-9]{24}$",
    )
    name: Optional[str] = Field(
        default=None,
        description="New habit name",
        min_length=1,
        max_length=100,
    )
    goal: Optional[float] = Field(
        default=None,
        description="New target goal value",
        ge=0.1,
        le=10000,
    )
    step: Optional[float] = Field(
        default=None,
        description="New increment step for numeric habits",
        ge=0.1,
        le=1000,
    )
    unit: Optional[str] = Field(
        default=None,
        description="New unit of measurement",
        max_length=20,
    )
    color: Optional[str] = Field(
        default=None,
        description="New hex color code",
        pattern=r"^#[0-9A-Fa-f]{6}$",
    )
    section_id: Optional[str] = Field(
        default=None,
        description="New time-of-day section ID",
        pattern=r"^[a-f0-9]{24}$",
    )
    repeat_rule: Optional[str] = Field(
        default=None,
        description="New RRULE recurrence pattern",
    )
    reminders: Optional[List[str]] = Field(
        default=None,
        description="New list of reminder times in HH:MM format",
        max_length=5,
    )
    target_days: Optional[int] = Field(
        default=None,
        description="New goal in days",
        ge=0,
        le=1000,
    )
    encouragement: Optional[str] = Field(
        default=None,
        description="New motivational message",
        max_length=200,
    )
    # NEW: Archive control (absorbs archive_habit/unarchive_habit)
    archived: Optional[bool] = Field(
        default=None,
        description="Set to true to archive the habit, false to unarchive it",
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class HabitDeleteInput(BaseMCPInput):
    """Input for deleting a habit."""

    habit_id: str = Field(
        ...,
        description="Habit ID to delete",
        pattern=r"^[a-f0-9]{24}$",
    )


class HabitCheckinItem(BaseModel):
    """Single habit check-in specification for batch operations."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    habit_id: str = Field(
        ...,
        description="Habit ID to check in",
        pattern=r"^[a-f0-9]{24}$",
    )
    value: float = Field(
        default=1.0,
        description="Check-in value. 1.0 for boolean habits, custom for numeric.",
        ge=0.1,
        le=10000,
    )
    checkin_date: Optional[str] = Field(
        default=None,
        description=name_the_zone(
            "Date to check in for (YYYY-MM-DD format). "
            "If not provided, checks in for today in TICKTICK_TIMEZONE. "
            "Use a past date to backdate the check-in."
        ),
        pattern=r"^\d{4}-\d{2}-\d{2}$",
    )


class CheckinHabitsInput(BaseMCPInput):
    """Record one or more habit check-ins."""

    checkins: List[HabitCheckinItem] = Field(
        ...,
        description="Check-ins to record (1-100). Useful for backdating multiple days.",
        min_length=1,
        max_length=100,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.MARKDOWN,
        description="Output format",
    )


class HabitCheckinsInput(BaseMCPInput):
    """Input for querying habit check-in history."""

    habit_ids: List[str] = Field(
        ...,
        description="List of habit IDs to query. Get habit IDs from ticktick_habits.",
        min_length=1,
    )
    after_stamp: int = Field(
        default=0,
        description="Date stamp (YYYYMMDD format, e.g., 20251201) to get check-ins after. 0 for all.",
        ge=0,
    )
    response_format: ResponseFormat = Field(
        default=ResponseFormat.JSON,
        description="Output format (JSON recommended for habit data)",
    )
