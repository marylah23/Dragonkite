from django.contrib import admin
from .models import Owner, Vehicle, Client, Booking

admin.site.register(Owner)
admin.site.register(Vehicle)
admin.site.register(Client)
admin.site.register(Booking)


# Register your models here.
