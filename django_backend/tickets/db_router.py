
class TicketDatabaseRouter:

    def db_for_read(self, model, **hints):
        if model._meta.app_label == "tickets":
            return "tms"
        return None

    def db_for_write(self, model, **hints):
        if model._meta.app_label == "tickets":
            return "tms"
        return None

    def allow_relation(self, obj1, obj2, **hints):
        if (
            obj1._meta.app_label == "tickets"
            and obj2._meta.app_label == "tickets"
        ):
            return True
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if app_label == "tickets":
            return False
        return None