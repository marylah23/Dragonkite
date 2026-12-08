from django.db import models
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.conf import settings
from django.db.models import Sum
import math

CAR_WASH_FEE = 300  # KSh per booking


def format_duration(delta):
    """Turn a time difference into text like '2 days 3 hrs' or '45 min'."""
    minutes = int(delta.total_seconds() // 60)
    days, rest = divmod(minutes, 1440)
    hours, mins = divmod(rest, 60)
    parts = []
    if days:
        parts.append(f"{days} day{'s' if days != 1 else ''}")
    if hours:
        parts.append(f"{hours} hr{'s' if hours != 1 else ''}")
    if not days and mins:
        parts.append(f"{mins} min")
    return ' '.join(parts) or 'under a minute'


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

    @property
    def photo_slug(self):
        return self.registration_number.strip().lower().replace(' ', '-')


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
    return_notes = models.TextField(blank=True)
    destination = models.CharField(max_length=100, blank=True)
    purpose = models.CharField(max_length=200, blank=True)
    late_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    car_wash_fee = models.DecimalField(max_digits=10, decimal_places=2, default=CAR_WASH_FEE)

    def __str__(self):
        return f"{self.client} - {self.vehicle}"

    @property
    def returned_late(self):
        return (
            self.actual_return is not None
            and self.actual_return > self.expected_return
        )

    @property
    def late_text(self):
        if not self.returned_late:
            return ''
        return format_duration(self.actual_return - self.expected_return)

    @property
    def overdue_text(self):
        now = timezone.now()
        if self.status == 'active' and self.actual_return is None and now > self.expected_return:
            return format_duration(now - self.expected_return)
        return ''

    @property
    def days(self):
        if self.actual_return and self.actual_return > self.expected_return:
            # Late: the planned days, plus every whole day late
            planned = max(1, math.ceil((self.expected_return - self.collection_date).total_seconds() / 86400))
            return planned + self.late_days
        end = self.actual_return or self.expected_return
        seconds = (end - self.collection_date).total_seconds()
        return max(1, math.ceil(seconds / 86400))

    @property
    def late_days(self):
        """Whole days late. Lateness of less than a day is not counted here."""
        if not self.returned_late:
            return 0
        return int((self.actual_return - self.expected_return).total_seconds() // 86400)

    @property
    def late_day_charge(self):
        return self.late_days * self.daily_rate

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

            clash = clashes.first()
            if clash:
                raise ValidationError(
                    f'This vehicle is already booked by {clash.client} '
                    f'({clash.get_status_display()}) from '
                    f'{timezone.localtime(clash.collection_date):%d %b %H:%M} to '
                    f'{timezone.localtime(clash.expected_return):%d %b %H:%M}.'
                )

    @property
    def amount_paid(self):
        return sum(p.amount for p in self.payments.all() if not p.voided)

    @property
    def balance(self):
        return self.amount + self.late_fee + self.car_wash_fee - self.amount_paid


# owner agreement table
class OwnerAgreement(models.Model):
    BASIS_CHOICES = [
        ('per_day', 'Fixed amount per day rented'),
        ('monthly', 'Fixed amount per month'),
        ('percentage', 'Percentage of rental income'),
    ]

    vehicle = models.OneToOneField(Vehicle, on_delete=models.PROTECT)
    basis = models.CharField(max_length=20, choices=BASIS_CHOICES, default='per_day')
    rate = models.DecimalField(max_digits=10, decimal_places=2)

    def __str__(self):
        return f"{self.vehicle} - {self.get_basis_display()}"

    def amount_due(self, revenue, days_rented):
        if self.basis == 'per_day':
            return self.rate * days_rented
        if self.basis == 'monthly':
            return self.rate
        return revenue * self.rate / 100


# payment table
class Payment(models.Model):
    METHOD_CHOICES = [
        ('mpesa', 'M-Pesa'),
        ('bank', 'Bank transfer'),
        ('cash', 'Cash'),
    ]

    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name='payments')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    paid_on = models.DateTimeField(default=timezone.now)
    method = models.CharField(max_length=20, choices=METHOD_CHOICES, default='mpesa')
    reference = models.CharField(max_length=50, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    voided = models.BooleanField(default=False)
    void_reason = models.CharField(max_length=200, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='voided_payments',
    )
    voided_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.booking.client} - KSh {self.amount}"


# expense table
class Expense(models.Model):
    CATEGORY_CHOICES = [
        ('repair', 'Repair'),
        ('service', 'Service'),
        ('insurance', 'Insurance'),
        ('other', 'Other'),
    ]

    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT, related_name='expenses')
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default='repair')
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    date = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    def __str__(self):
        return f"{self.vehicle} - {self.get_category_display()} - KSh {self.amount}"


    