from django.contrib import admin
from .models import Owner, Vehicle, Client, Booking, OwnerAgreement, Payment, Expense

admin.site.register(Owner)
admin.site.register(Vehicle)
admin.site.register(Client)
admin.site.register(Booking)
admin.site.register(OwnerAgreement)
admin.site.register(Payment)
admin.site.register(Expense)


# Register your models here.
