from django.db import models
from django.core.exceptions import ValidationError
import math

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

    @property
    def returned_late(self):
        return (
            self.actual_return is not None
            and self.actual_return > self.expected_return
        )

    @property
    def days(self):
        end = self.actual_return or self.expected_return
        seconds = (end - self.collection_date).total_seconds()
        return max(1, math.ceil(seconds / 86400))

    @property
    def amount(self):
        return self.days * self.daily_rate

    def clean(self):
        if not (self.vehicle_id and self.collection_date and self.expected_return):
            return

        if self.expected_return <= self.collection_date:
            raise ValidationError('Expected return must be after the collection date.')

        if self.status in ('reserved', 'active'):
            clashes = Booking.objects.filter(
                vehicle_id=self.vehicle_id,
                status__in=['reserved', 'active'],
                collection_date__lt=self.expected_return,
                expected_return__gt=self.collection_date,
            ).exclude(pk=self.pk)

            if clashes.exists():
                raise ValidationError('This vehicle is already booked for those dates.')
    