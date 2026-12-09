from django.contrib import admin
from .models import (
    Booking, Client, Expense, InspectionAuditLog, InspectionDamage,
    InspectionItem, InspectionPhoto, Owner, OwnerAgreement, Payment,
    Vehicle, VehicleInspection,
)

admin.site.register(Owner)
admin.site.register(Vehicle)
admin.site.register(Client)
admin.site.register(Booking)
admin.site.register(OwnerAgreement)
admin.site.register(Payment)
admin.site.register(Expense)
admin.site.register(VehicleInspection)
admin.site.register(InspectionItem)
admin.site.register(InspectionDamage)
admin.site.register(InspectionPhoto)
admin.site.register(InspectionAuditLog)


# Register your models here.
