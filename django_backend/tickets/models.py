
from django.db import models


class Customer(models.Model):
    customer_id = models.CharField(max_length=50, primary_key=True)
    name = models.CharField(max_length=255)
    email = models.CharField(max_length=255, unique=True)
    company_name = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        managed = False
        db_table = "customers"

    def __str__(self):
        return self.name


class Product(models.Model):
    product_id = models.CharField(max_length=50, primary_key=True)
    product_name = models.CharField(max_length=255)
    model = models.CharField(max_length=255, null=True, blank=True)
    site = models.CharField(max_length=255, null=True, blank=True)

    class Meta:
        managed = False
        db_table = "products"

    def __str__(self):
        return self.product_name


class CustomerProduct(models.Model):
    pk = models.CompositePrimaryKey("customer_id", "product_id")

    customer_id = models.CharField(max_length=50)
    product_id = models.CharField(max_length=50)

    class Meta:
        managed = False
        db_table = "customer_products"


class Ticket(models.Model):
    ticket_id = models.CharField(max_length=50, primary_key=True)
    customer_id = models.CharField(max_length=50)
    product_id = models.CharField(max_length=50)
    site = models.CharField(max_length=255, null=True, blank=True)
    subject = models.TextField(null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    category = models.CharField(max_length=100, null=True, blank=True)
    priority = models.CharField(max_length=50, null=True, blank=True)
    status = models.CharField(max_length=50, null=True, blank=True)
    source = models.CharField(max_length=100, null=True, blank=True)
    message_id = models.TextField(null=True, blank=True)
    thread_id = models.TextField(null=True, blank=True)
    created_at = models.TextField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "tickets"

    def __str__(self):
        return self.ticket_id


class TicketComment(models.Model):
    id = models.AutoField(primary_key=True)

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.DO_NOTHING,
        db_column="ticket_id",
        to_field="ticket_id",
        related_name="comments",
        db_constraint=False,
    )

    comment = models.TextField()
    message_id = models.TextField(null=True, blank=True)
    thread_id = models.TextField(null=True, blank=True)
    created_at = models.TextField()

    class Meta:
        managed = False
        db_table = "ticket_comments"

    def __str__(self):
        return f"Comment for {self.ticket_id}"


class ProcessedMessage(models.Model):
    message_id = models.TextField(primary_key=True)
    thread_id = models.TextField(null=True, blank=True)
    processed_at = models.TextField()
    status = models.CharField(max_length=50, default="COMPLETED")
    processing_started_at = models.TextField(null=True, blank=True)
    processing_token = models.TextField(null=True, blank=True)
    
    class Meta:
        managed = False
        db_table = "processed_messages"

    def __str__(self):
        return self.message_id


class ReviewQueue(models.Model):
    id = models.AutoField(primary_key=True)
    message_id = models.TextField(null=True, blank=True)
    reason = models.TextField(null=True, blank=True)
    payload = models.TextField(null=True, blank=True)
    status = models.CharField(max_length=50, default="PENDING")
    created_at = models.TextField()
    processing_started_at = models.TextField(null=True, blank=True)

    class Meta:
        managed = False
        db_table = "review_queue"

    def __str__(self):
        return f"Review {self.id}: {self.status}"


class AuditLog(models.Model):
    id = models.AutoField(primary_key=True)
    message_id = models.TextField(null=True, blank=True)
    stage = models.TextField(null=True, blank=True)
    detail = models.TextField(null=True, blank=True)
    created_at = models.TextField()

    class Meta:
        managed = False
        db_table = "audit_log"

    def __str__(self):
        return f"{self.stage} - {self.message_id}"