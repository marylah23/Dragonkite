from django.contrib import admin
from .models import Owner, Vehicle, Client, Booking, OwnerAgreement

admin.site.register(Owner)
admin.site.register(Vehicle)
admin.site.register(Client)
admin.site.register(Booking)
admin.site.register(OwnerAgreement)


# Register your models here.
