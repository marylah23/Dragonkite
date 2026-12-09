from decimal import Decimal

from django.db import migrations, models
from django.core.validators import MinValueValidator
from django.db.models import F, Q
from django.db.models.functions import Lower


def validate_existing_records(apps, schema_editor):
    Vehicle = apps.get_model('core', 'Vehicle')
    Client = apps.get_model('core', 'Client')
    Booking = apps.get_model('core', 'Booking')
    Payment = apps.get_model('core', 'Payment')
    Expense = apps.get_model('core', 'Expense')
    OwnerAgreement = apps.get_model('core', 'OwnerAgreement')

    problems = []

    seen = {}
    for value in Vehicle.objects.exclude(registration_number__isnull=True).values_list(
        'registration_number', flat=True
    ):
        normalized = value.strip().lower()
        if normalized:
            seen.setdefault(normalized, 0)
            seen[normalized] += 1
    duplicates = [value for value, count in seen.items() if count > 1]
    if duplicates:
        problems.append(
            'duplicate vehicle registration numbers: ' + ', '.join(sorted(duplicates)[:10])
        )

    seen = {}
    for value in Client.objects.exclude(id_number__isnull=True).values_list('id_number', flat=True):
        normalized = value.strip().lower()
        if normalized:
            seen.setdefault(normalized, 0)
            seen[normalized] += 1
    duplicates = [value for value, count in seen.items() if count > 1]
    if duplicates:
        problems.append(
            'duplicate client ID numbers: ' + ', '.join(sorted(duplicates)[:10])
        )

    invalid_vehicle = Vehicle.objects.filter(registration_number__isnull=True)[:1].exists()
    if invalid_vehicle:
        problems.append('vehicles with null registration numbers')

    invalid_booking_dates = Booking.objects.filter(expected_return__lte=F('collection_date'))[:1].exists()
    if invalid_booking_dates:
        problems.append('bookings whose expected return is not after collection')

    if Booking.objects.filter(daily_rate__lte=0)[:1].exists():
        problems.append('bookings with non-positive daily rental rates')
    if Booking.objects.filter(late_fee__lt=0)[:1].exists():
        problems.append('bookings with negative late fees')
    if Booking.objects.filter(car_wash_fee__lt=0)[:1].exists():
        problems.append('bookings with negative car-wash fees')
    if Payment.objects.filter(amount__lte=0)[:1].exists():
        problems.append('payments with non-positive amounts')
    if Expense.objects.filter(amount__lte=0)[:1].exists():
        problems.append('expenses with non-positive amounts')
    if OwnerAgreement.objects.filter(rate__lte=0)[:1].exists():
        problems.append('owner agreements with non-positive rates')

    if problems:
        raise RuntimeError(
            'Database integrity migration blocked; no existing records were changed. '
            'Resolve these issues before retrying: ' + '; '.join(problems)
        )


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0011_booking_car_wash_fee'),
    ]

    operations = [
        migrations.RunPython(validate_existing_records, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='booking',
            name='daily_rate',
            field=models.DecimalField(
                decimal_places=2,
                max_digits=10,
                validators=[MinValueValidator(Decimal('0.01'))],
            ),
        ),
        migrations.AlterField(
            model_name='booking',
            name='late_fee',
            field=models.DecimalField(
                decimal_places=2,
                default=0,
                max_digits=10,
                validators=[MinValueValidator(Decimal('0'))],
            ),
        ),
        migrations.AlterField(
            model_name='booking',
            name='car_wash_fee',
            field=models.DecimalField(
                decimal_places=2,
                default=300,
                max_digits=10,
                validators=[MinValueValidator(Decimal('0'))],
            ),
        ),
        migrations.AlterField(
            model_name='owneragreement',
            name='rate',
            field=models.DecimalField(
                decimal_places=2,
                max_digits=10,
                validators=[MinValueValidator(Decimal('0.01'))],
            ),
        ),
        migrations.AlterField(
            model_name='payment',
            name='amount',
            field=models.DecimalField(
                decimal_places=2,
                max_digits=10,
                validators=[MinValueValidator(Decimal('0.01'))],
            ),
        ),
        migrations.AlterField(
            model_name='expense',
            name='amount',
            field=models.DecimalField(
                decimal_places=2,
                max_digits=10,
                validators=[MinValueValidator(Decimal('0.01'))],
            ),
        ),
        migrations.AddConstraint(
            model_name='vehicle',
            constraint=models.UniqueConstraint(
                Lower('registration_number'),
                name='unique_vehicle_registration_ci',
            ),
        ),
        migrations.AddConstraint(
            model_name='client',
            constraint=models.UniqueConstraint(
                Lower('id_number'),
                name='unique_client_id_number_ci',
            ),
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.CheckConstraint(
                condition=Q(expected_return__gt=F('collection_date')),
                name='booking_expected_after_collection',
            ),
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.CheckConstraint(
                condition=Q(daily_rate__gt=0),
                name='booking_daily_rate_positive',
            ),
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.CheckConstraint(
                condition=Q(late_fee__gte=0),
                name='booking_late_fee_nonnegative',
            ),
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.CheckConstraint(
                condition=Q(car_wash_fee__gte=0),
                name='booking_car_wash_fee_nonnegative',
            ),
        ),
        migrations.AddConstraint(
            model_name='owneragreement',
            constraint=models.CheckConstraint(
                condition=Q(rate__gt=0),
                name='owner_agreement_rate_positive',
            ),
        ),
        migrations.AddConstraint(
            model_name='payment',
            constraint=models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='payment_amount_positive',
            ),
        ),
        migrations.AddConstraint(
            model_name='expense',
            constraint=models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='expense_amount_positive',
            ),
        ),
        migrations.AddIndex(
            model_name='booking',
            index=models.Index(
                fields=['vehicle', 'status', 'collection_date'],
                name='booking_vehicle_status_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='booking',
            index=models.Index(
                fields=['status', 'expected_return'],
                name='booking_status_return_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='payment',
            index=models.Index(
                fields=['booking', 'paid_on'],
                name='payment_booking_paid_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='payment',
            index=models.Index(
                fields=['paid_on', 'voided'],
                name='payment_paid_voided_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='expense',
            index=models.Index(
                fields=['vehicle', 'date'],
                name='expense_vehicle_date_idx',
            ),
        ),
    ]
