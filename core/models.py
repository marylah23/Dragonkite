from django.db import models


# owner table
class Owner(models.Model):
    full_name = models.CharField(max_length=100)
    phone = models.CharField(max_length=20)

    def __str__(self):
        return self.full_name


# vehicle table
class Vehicle(models.Model):
    registration_number = models.CharField(max_length=20)
    make = models.CharField(max_length=50)
    model_name = models.CharField(max_length=50)
    owner = models.ForeignKey(Owner, on_delete=models.PROTECT)

    def __str__(self):
        return self.registration_number


# clients table
class Client(models.Model):
    full_name = models.CharField(max_length=100)
    phone = models.CharField(max_length=20)
    email = models.EmailField(blank=True)
    id_number = models.CharField(max_length=20)
    driving_licence_number = models.CharField(max_length=30)

    def __str__(self):
        return self.full_name


# booking class
# booking table
class Booking(models.Model):
    STATUS_CHOICES = [
        ('reserved', 'Reserved'),
        ('active', 'Active'),
        ('returned', 'Returned'),
        ('cancelled', 'Cancelled'),
    ]

    client = models.ForeignKey(Client, on_delete=models.PROTECT)
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT)
    collection_date = models.DateTimeField()
    expected_return = models.DateTimeField()
    actual_return = models.DateTimeField(null=True, blank=True)
    daily_rate = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='reserved')

    def __str__(self):
        return f"{self.client} - {self.vehicle}"
    