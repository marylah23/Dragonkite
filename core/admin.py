from django.contrib import admin
from .models import Owner, Vehicle, Client

admin.site.register(Owner)
admin.site.register(Vehicle)
admin.site.register(Client)

# Register your models here.
