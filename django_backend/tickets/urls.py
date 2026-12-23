
from django.urls import path
from . import views

urlpatterns = [
    path("health/", views.health_check, name="health_check"),

    path("process-email", views.process_email_view, name="process_email"),
    path("save-csv-row", views.save_csv_row, name="save_csv_row"),
    path("review-queue", views.review_queue, name="review_queue"),
    path("review-approve", views.review_approve, name="review_approve"),
    path("review-reject", views.review_reject, name="review_reject"),
    path("review-ignore", views.review_ignore, name="review_ignore"),
    path("dashboard/", views.management_dashboard, name="management_dashboard"),
]
