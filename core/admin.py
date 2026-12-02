from django.contrib import admin
from .models import Owner, Vehicle, Client, Booking, OwnerAgreement, Payment

admin.site.register(Owner)
admin.site.register(Vehicle)
admin.site.register(Client)
admin.site.register(Booking)
admin.site.register(OwnerAgreement)
admin.site.register(Payment)


# Register your models here.
