from django.db import models
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db.models import F, Q
from django.db.models.functions import Lower
from decimal import Decimal
import math
from urllib.parse import quote

CAR_WASH_FEE = 300  # KSh per booking

WHATSAPP_THANKS = (
    "Hello {name}, thank you for choosing Dragonkite Kenya Ltd. "
    "We wish you a safe journey in the {vehicle}! Safari njema."
)


def whatsapp_number(phone):
    """Turn a Kenyan phone number into the 254... format that WhatsApp needs."""
    digits = ''.join(ch for ch in (phone or '') if ch.isdigit())
    if digits.startswith('254') and len(digits) == 12:
        return digits
    if digits.startswith('0') and len(digits) == 10:
        return '254' + digits[1:]
    if len(digits) == 9 and digits[0] in '17':
        return '254' + digits
    return ''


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
    full_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=30, blank=True)
    is_business = models.BooleanField(default=False, help_text="Tick for the company itself (cars it owns outright)")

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

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower('registration_number'),
                name='unique_vehicle_registration_ci',
            ),
        ]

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

    class Meta:
        constraints = [
            models.UniqueConstraint(
                Lower('id_number'),
                name='unique_client_id_number_ci',
            ),
        ]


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
    daily_rate = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='reserved')
    return_notes = models.TextField(blank=True)
    destination = models.CharField(max_length=100, blank=True)
    purpose = models.CharField(max_length=200, blank=True)
    late_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=0,
        validators=[MinValueValidator(Decimal('0'))],
    )
    car_wash_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=CAR_WASH_FEE,
        validators=[MinValueValidator(Decimal('0'))],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(expected_return__gt=F('collection_date')),
                name='booking_expected_after_collection',
            ),
            models.CheckConstraint(
                condition=Q(daily_rate__gt=0),
                name='booking_daily_rate_positive',
            ),
            models.CheckConstraint(
                condition=Q(late_fee__gte=0),
                name='booking_late_fee_nonnegative',
            ),
            models.CheckConstraint(
                condition=Q(car_wash_fee__gte=0),
                name='booking_car_wash_fee_nonnegative',
            ),
        ]
        indexes = [
            models.Index(fields=['vehicle', 'status', 'collection_date'], name='booking_vehicle_status_idx'),
            models.Index(fields=['status', 'expected_return'], name='booking_status_return_idx'),
        ]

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


    @property
    def whatsapp_url(self):
        number = whatsapp_number(self.client.phone)
        if not number:
            return ''
        full_name = self.client.full_name.strip().title() or 'there'
        text = WHATSAPP_THANKS.format(
            name=full_name,
            vehicle=f"{self.vehicle.make} {self.vehicle.model_name}",
        )
        return f"https://wa.me/{number}?text={quote(text, safe='')}"

    def clean(self):
        from .services import booking_conflicts

        if not (self.vehicle_id and self.collection_date and self.expected_return):
            return

        if self.expected_return <= self.collection_date:
            raise ValidationError('Expected return must be after the collection date.')

        if self.pk and self.amount_paid > self.amount + self.late_fee + self.car_wash_fee:
            raise ValidationError(
                'The booking charge cannot be less than the payments already recorded.'
            )

        if self.status in ('reserved', 'active'):
            clashes = booking_conflicts(
                self.vehicle_id,
                self.collection_date,
                self.expected_return,
                exclude_pk=self.pk,
            )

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
        return sum(
            (p.amount for p in self.payments.all() if not p.voided),
            Decimal('0'),
        )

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
    rate = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(rate__gt=0),
                name='owner_agreement_rate_positive',
            ),
        ]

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
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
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

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='payment_amount_positive',
            ),
        ]
        indexes = [
            models.Index(fields=['booking', 'paid_on'], name='payment_booking_paid_idx'),
            models.Index(fields=['paid_on', 'voided'], name='payment_paid_voided_idx'),
        ]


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
    amount = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))],
    )
    date = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True
    )

    def __str__(self):
        return f"{self.vehicle} - {self.get_category_display()} - KSh {self.amount}"

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='expense_amount_positive',
            ),
        ]
        indexes = [
            models.Index(fields=['vehicle', 'date'], name='expense_vehicle_date_idx'),
        ]


class VehicleInspection(models.Model):
    INSPECTION_TYPES = [
        ('pre_hire', 'Pre-Hire Inspection'),
        ('post_hire', 'Post-Hire Inspection'),
    ]
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('in_progress', 'In Progress'),
        ('completed', 'Completed'),
        ('requires_review', 'Requires Review'),
        ('approved', 'Approved'),
    ]
    CONDITION_CHOICES = [
        ('excellent', 'Excellent'),
        ('good', 'Good'),
        ('fair', 'Fair'),
        ('poor', 'Poor'),
    ]
    FUEL_CHOICES = [
        ('full', 'Full'),
        ('three_quarters', '3/4'),
        ('half', '1/2'),
        ('quarter', '1/4'),
        ('empty', 'Empty'),
    ]

    reference = models.CharField(max_length=30, unique=True, editable=False)
    booking = models.ForeignKey(
        Booking, on_delete=models.PROTECT, related_name='inspections'
    )
    vehicle = models.ForeignKey(
        Vehicle, on_delete=models.PROTECT, related_name='inspections'
    )
    inspection_type = models.CharField(max_length=20, choices=INSPECTION_TYPES)
    inspection_date = models.DateTimeField(default=timezone.now)
    inspector = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='vehicle_inspections',
    )
    odometer_reading = models.PositiveIntegerField(null=True, blank=True)
    fuel_level = models.CharField(max_length=20, choices=FUEL_CHOICES, blank=True)
    overall_condition = models.CharField(
        max_length=20, choices=CONDITION_CHOICES, default='good'
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    notes = models.TextField(blank=True)
    roadworthiness_notes = models.TextField(
        blank=True,
        help_text='Visual observations only; not a certified mechanical examination.',
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='reviewed_vehicle_inspections',
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='approved_vehicle_inspections',
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['booking', 'inspection_type'],
                name='unique_inspection_per_booking_type',
            ),
        ]
        indexes = [
            models.Index(fields=['vehicle', 'inspection_date'], name='inspection_vehicle_date_idx'),
            models.Index(fields=['status', 'inspection_type'], name='inspection_status_type_idx'),
        ]
        ordering = ['-inspection_date', '-pk']

    def __str__(self):
        return f"{self.reference} - {self.vehicle.registration_number}"

    def clean(self):
        if self.vehicle_id and self.booking_id:
            if self.booking.vehicle_id != self.vehicle_id:
                raise ValidationError({
                    'vehicle': 'The selected vehicle does not belong to this booking.',
                })
        if self.inspection_type == 'post_hire' and self.booking_id:
            if not VehicleInspection.objects.filter(
                booking=self.booking,
                inspection_type='pre_hire',
            ).exclude(pk=self.pk).exists():
                raise ValidationError({
                    'inspection_type': 'A pre-hire inspection is required before a post-hire inspection.',
                })

    def save(self, *args, **kwargs):
        if not self.reference:
            date = timezone.localdate(self.inspection_date)
            prefix = f"VI-{date:%Y%m%d}-"
            last = VehicleInspection.objects.filter(reference__startswith=prefix).order_by('-reference').first()
            sequence = 1
            if last:
                try:
                    sequence = int(last.reference.rsplit('-', 1)[1]) + 1
                except (TypeError, ValueError):
                    pass
            self.reference = f"{prefix}{sequence:04d}"
        super().save(*args, **kwargs)

    @property
    def is_locked(self):
        return self.status == 'approved'


class InspectionItem(models.Model):
    CONDITION_CHOICES = [
        ('good', 'Good condition'),
        ('minor', 'Minor damage'),
        ('major', 'Major damage'),
        ('na', 'Not applicable'),
    ]
    CATEGORY_CHOICES = [
        ('exterior', 'Exterior'),
        ('interior', 'Interior'),
        ('mechanical', 'Mechanical / Operational'),
    ]

    inspection = models.ForeignKey(
        VehicleInspection, on_delete=models.CASCADE, related_name='items'
    )
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    name = models.CharField(max_length=100)
    condition = models.CharField(max_length=20, choices=CONDITION_CHOICES)
    notes = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['inspection', 'category', 'name'],
                name='unique_inspection_checklist_item',
            ),
        ]
        ordering = ['category', 'name']

    def __str__(self):
        return f"{self.name}: {self.get_condition_display()}"


class InspectionDamage(models.Model):
    SEVERITY_CHOICES = [
        ('minor', 'Minor'),
        ('major', 'Major'),
        ('critical', 'Critical'),
    ]
    inspection = models.ForeignKey(
        VehicleInspection, on_delete=models.CASCADE, related_name='damages'
    )
    description = models.CharField(max_length=300)
    location = models.CharField(max_length=100)
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES)
    existed_before_rental = models.BooleanField(default=False)
    newly_identified = models.BooleanField(default=False)
    remarks = models.TextField(blank=True)

    def __str__(self):
        return f"{self.location}: {self.description}"


def inspection_photo_upload(instance, filename):
    return f"inspection-photos/{instance.inspection.reference}/{filename}"


class InspectionPhoto(models.Model):
    CATEGORY_CHOICES = [
        ('front', 'Front view'),
        ('rear', 'Rear view'),
        ('left', 'Left side'),
        ('right', 'Right side'),
        ('interior', 'Interior'),
        ('dashboard', 'Dashboard and odometer'),
        ('existing_damage', 'Existing damage'),
        ('new_damage', 'Newly identified damage'),
        ('additional', 'Additional photographs'),
    ]

    inspection = models.ForeignKey(
        VehicleInspection, on_delete=models.CASCADE, related_name='photos'
    )
    image = models.ImageField(upload_to=inspection_photo_upload)
    category = models.CharField(max_length=30, choices=CATEGORY_CHOICES, default='additional')
    description = models.CharField(max_length=200, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)


class InspectionAuditLog(models.Model):
    inspection = models.ForeignKey(
        VehicleInspection, on_delete=models.CASCADE, related_name='audit_logs'
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    action = models.CharField(max_length=100)
    details = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class Notification(models.Model):
    TYPE_CHOICES = [
        ('booking', 'Booking'),
        ('payment', 'Payment'),
        ('return', 'Return'),
        ('inspection', 'Inspection'),
        ('administration', 'Administration'),
    ]

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    notification_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    title = models.CharField(max_length=120)
    message = models.CharField(max_length=300)
    target_url = models.CharField(max_length=255, blank=True)
    event_key = models.CharField(max_length=160)
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['recipient', 'event_key'],
                name='unique_notification_recipient_event',
            ),
        ]
        indexes = [
            models.Index(fields=['recipient', 'read_at', 'created_at'], name='notif_recipient_read_idx'),
        ]
        ordering = ['-created_at', '-pk']

    def __str__(self):
        return f"{self.recipient}: {self.title}"

    @property
    def is_read(self):
        return self.read_at is not None
class VehicleInsurance(models.Model):
    vehicle = models.OneToOneField(Vehicle, on_delete=models.CASCADE, related_name='insurance')
    company = models.CharField('Insurance company', max_length=120)
    policy_number = models.CharField('Insurance policy', max_length=60)
    expiry_date = models.DateField()

    class Meta:
        ordering = ['expiry_date']

    @property
    def days_left(self):
        from django.utils import timezone
        return (self.expiry_date - timezone.localdate()).days

    def __str__(self):
        return f'{self.vehicle} · {self.policy_number}'
