from django.db.models import Q
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone


ACTIVE_BOOKING_STATUSES = ('reserved', 'active')


def booking_conflicts(vehicle_id, collection_date, expected_return, exclude_pk=None):
    from .models import Booking

    conflicts = Booking.objects.filter(
        vehicle_id=vehicle_id,
        status__in=ACTIVE_BOOKING_STATUSES,
        collection_date__lt=expected_return,
        expected_return__gt=collection_date,
    )
    if exclude_pk is not None:
        conflicts = conflicts.exclude(pk=exclude_pk)
    return conflicts


def busy_vehicle_ids(now):
    from .models import Booking

    return Booking.objects.filter(
        Q(status='active', actual_return__isnull=True)
        | Q(
            status='reserved',
            collection_date__lte=now,
            expected_return__gt=now,
        )
    ).values_list('vehicle_id', flat=True)


def vehicle_available(vehicle_id, collection_date, expected_return, exclude_pk=None):
    return not booking_conflicts(
        vehicle_id,
        collection_date,
        expected_return,
        exclude_pk=exclude_pk,
    ).exists()


def notify_staff(notification_type, title, message, event_key, target_url=''):
    User = get_user_model()
    recipients = User.objects.filter(is_active=True).filter(
        Q(is_superuser=True)
        | Q(groups__name__in=['Employee', 'Administrator'])
    ).distinct()
    created = 0
    from .models import Notification

    for recipient in recipients.iterator():
        _, was_created = Notification.objects.get_or_create(
            recipient=recipient,
            event_key=event_key,
            defaults={
                'notification_type': notification_type,
                'title': title,
                'message': message,
                'target_url': target_url,
            },
        )
        created += int(was_created)
    return created


def sync_operational_notifications():
    now = timezone.now()
    today = timezone.localdate()
    from .models import Booking

    overdue = Booking.objects.filter(
        status='active',
        actual_return__isnull=True,
        expected_return__lt=now,
    ).select_related('vehicle', 'client')
    for booking in overdue:
        notify_staff(
            'return',
            'Vehicle return overdue',
            f'{booking.vehicle.registration_number} was due back on '
            f'{timezone.localtime(booking.expected_return):%d %b}.',
            f'return-overdue:{booking.pk}:{booking.expected_return.date()}',
            reverse('returns_list'),
        )

    due_today = Booking.objects.filter(
        status='active',
        actual_return__isnull=True,
        expected_return__date=today,
    ).select_related('vehicle', 'client')
    for booking in due_today:
        notify_staff(
            'return',
            'Vehicle due back today',
            f'{booking.vehicle.registration_number} is due back today.',
            f'return-due:{booking.pk}:{today.isoformat()}',
            reverse('returns_list'),
        )
