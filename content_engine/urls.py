from django.urls import path

from content_engine import views


urlpatterns = [
    path("", views.review_queue, name="queue"),
    path("plans/<int:plan_id>/", views.review_plan_detail, name="plan-detail"),
    path(
        "plans/<int:plan_id>/groups/<path:group_key>/approve/",
        views.approve_group,
        name="approve-group",
    ),
    path(
        "plans/<int:plan_id>/groups/<path:group_key>/reject/",
        views.reject_group,
        name="reject-group",
    ),
    path(
        "plans/<int:plan_id>/groups/<path:group_key>/caption/",
        views.edit_group_caption,
        name="edit-caption",
    ),
    path(
        "plans/<int:plan_id>/groups/<path:group_key>/planned-time/",
        views.edit_group_planned_time,
        name="edit-planned-time",
    ),
    path(
        "plans/<int:plan_id>/approve-all/",
        views.approve_all,
        name="approve-all",
    ),
    path(
        "artifacts/<int:job_id>/",
        views.artifact_preview,
        name="artifact-preview",
    ),
    path(
        "artifacts/<int:job_id>/<int:position>/",
        views.artifact_preview,
        name="artifact-slide-preview",
    ),
]
