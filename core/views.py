from django.db.models import F
from django.shortcuts import render
from django.utils import timezone

from .models import Booking, Vehicle


def landing(request):
    return render(request, 'core/landing.html')


def employee_dashboard(request):
    now = timezone.now()
    today = timezone.localdate()

    active_bookings = Booking.objects.filter(status='active')
    available_vehicles = Vehicle.objects.exclude(booking__status='active')

    context = {
        'now': now,
        'total_vehicles': Vehicle.objects.count(),
        'available_vehicles': available_vehicles,
        'available_count': available_vehicles.count(),
        'leased_count': Vehicle.objects.filter(booking__status='active').distinct().count(),
        'returns_today': active_bookings.filter(expected_return__date=today).count(),
        'upcoming_returns': active_bookings.order_by('expected_return')[:5],
        'recent_bookings': Booking.objects.order_by('-id')[:5],
    }
    return render(request, 'core/employee_dashboard.html', context)


def admin_dashboard(request):
    now = timezone.now()
    today = timezone.localdate()

    # Bookings that earn money this month (reserved and cancelled ones do not)
    month_bookings = list(
        Booking.objects.filter(
            status__in=['active', 'returned'],
            collection_date__year=today.year,
            collection_date__month=today.month,
        ).select_related('vehicle')
    )

    revenue = sum(b.amount for b in month_bookings)

    # Revenue and number of bookings for each vehicle
    per_vehicle = {}
    for b in month_bookings:
        row = per_vehicle.setdefault(
            b.vehicle_id, {'vehicle': b.vehicle, 'bookings': 0, 'revenue': 0}
        )
        row['bookings'] += 1
        row['revenue'] += b.amount
    vehicle_rows = sorted(per_vehicle.values(), key=lambda r: r['revenue'], reverse=True)[:5]

    # Revenue for each week of the month (days 1-7, 8-14, 15-21, 22 onwards)
    weeks = [0, 0, 0, 0]
    for b in month_bookings:
        day = timezone.localtime(b.collection_date).day
        weeks[min((day - 1) // 7, 3)] += b.amount
    top = max(weeks) or 1
    week_bars = [
        {'label': f'Week {i + 1}', 'height': round(w / top * 100)}
        for i, w in enumerate(weeks)
    ]

    context = {
        'total_vehicles': Vehicle.objects.count(),
        'available_count': Vehicle.objects.exclude(booking__status='active').count(),
        'leased_count': Vehicle.objects.filter(booking__status='active').distinct().count(),
        'revenue': revenue,
        'month_name': today.strftime('%B %Y'),
        'vehicle_rows': vehicle_rows,
        'week_bars': week_bars,
        'overdue': Booking.objects.filter(
            status='active', expected_return__lt=now
        ).select_related('client', 'vehicle'),
        'late_returns': Booking.objects.filter(
            status='returned', actual_return__gt=F('expected_return')
        ).select_related('client', 'vehicle').order_by('-actual_return')[:5],
    }
    return render(request, 'core/admin_dashboard.html', context)