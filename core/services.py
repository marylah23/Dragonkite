from django.db.models import Q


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
