from zoneinfo import ZoneInfo

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from content_engine.models import DailyContentPlan
from content_engine.services.review import (
    ReviewArtifactUnavailable,
    approve_daily_plan,
    approve_selection_group,
    get_review_plan,
    get_review_queue,
    parse_plan_local_datetime,
    reject_selection_group,
    resolve_review_artifact,
    update_selection_caption,
    update_selection_planned_time,
)


def _error_message(exc):
    values = getattr(exc, "messages", None)
    return values[0] if values else str(exc)


def _plan_redirect(plan_id):
    return redirect("content_review:plan-detail", plan_id=plan_id)


@staff_member_required(login_url="admin:login")
def review_queue(request):
    queue = get_review_queue(page=request.GET.get("page", 1))
    return render(request, "content_engine/review_queue.html", {"queue": queue})


@staff_member_required(login_url="admin:login")
def review_plan_detail(request, plan_id):
    try:
        plan = get_review_plan(plan_id)
    except DailyContentPlan.DoesNotExist as exc:
        raise Http404("Review plan was not found.") from exc
    return render(request, "content_engine/review_plan.html", {"plan": plan})


@staff_member_required(login_url="admin:login")
@require_POST
def approve_group(request, plan_id, group_key):
    try:
        result = approve_selection_group(plan_id, group_key)
    except ValidationError as exc:
        messages.error(request, _error_message(exc))
    else:
        if result.disposition == "already_scheduled":
            messages.info(request, "This editorial selection was already scheduled.")
        else:
            messages.success(request, "Editorial selection approved and scheduled.")
    return _plan_redirect(plan_id)


@staff_member_required(login_url="admin:login")
@require_POST
def reject_group(request, plan_id, group_key):
    try:
        result = reject_selection_group(plan_id, group_key)
    except ValidationError as exc:
        messages.error(request, _error_message(exc))
    else:
        if result.disposition == "already_rejected":
            messages.info(request, "This editorial selection was already rejected.")
        else:
            messages.success(request, "Editorial selection rejected and cancelled.")
    return _plan_redirect(plan_id)


@staff_member_required(login_url="admin:login")
@require_POST
def approve_all(request, plan_id):
    try:
        result = approve_daily_plan(plan_id)
    except ValidationError as exc:
        messages.error(request, _error_message(exc))
    else:
        if result.disposition == "already_reviewed":
            messages.info(request, "This daily plan was already reviewed.")
        elif result.disposition == "reviewed":
            messages.success(request, "Empty daily plan marked reviewed.")
        else:
            messages.success(request, "All remaining editorial selections were scheduled.")
    return _plan_redirect(plan_id)


@staff_member_required(login_url="admin:login")
@require_POST
def edit_group_caption(request, plan_id, group_key):
    try:
        update_selection_caption(plan_id, group_key, request.POST.get("caption_text"))
    except ValidationError as exc:
        messages.error(request, _error_message(exc))
    else:
        messages.success(request, "Caption updated for every pending destination.")
    return _plan_redirect(plan_id)


@staff_member_required(login_url="admin:login")
@require_POST
def edit_group_planned_time(request, plan_id, group_key):
    try:
        plan = DailyContentPlan.objects.only("timezone").get(pk=plan_id)
        scheduled_for = parse_plan_local_datetime(
            request.POST.get("scheduled_for"),
            timezone_name=plan.timezone,
        )
        update_selection_planned_time(plan_id, group_key, scheduled_for)
    except DailyContentPlan.DoesNotExist as exc:
        raise Http404("Review plan was not found.") from exc
    except (ValidationError, ValueError) as exc:
        messages.error(request, _error_message(exc))
    else:
        local_value = scheduled_for.astimezone(ZoneInfo(plan.timezone))
        messages.success(
            request,
            f"Planned publication time updated to {local_value:%d %b %Y, %H:%M}.",
        )
    return _plan_redirect(plan_id)


@staff_member_required(login_url="admin:login")
def artifact_preview(request, job_id, position=None):
    try:
        artifact = resolve_review_artifact(job_id, position=position)
    except ReviewArtifactUnavailable as exc:
        raise Http404("Preview artifact is unavailable.") from exc
    try:
        file_handle = artifact.path.open("rb")
    except OSError as exc:
        raise Http404("Preview artifact is unavailable.") from exc
    response = FileResponse(
        file_handle,
        as_attachment=False,
        filename=artifact.filename,
        content_type=artifact.content_type,
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
