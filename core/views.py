import csv
import os
from io import BytesIO
from datetime import timedelta
from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model, update_session_auth_hash
from django.contrib.auth import views as auth_views
from django.contrib.messages.views import SuccessMessageMixin
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.contrib.auth.models import Group
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, F, Q
from django.core.paginator import Paginator
from django.forms import DateInput, modelform_factory, modelformset_factory
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.text import slugify
from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image as RLImage,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from PIL import Image as PILImage
from xml.sax.saxutils import escape

from .forms import (
    BookingForm, ClientForm, ExpenseForm, PaymentForm, ReturnForm, RoleForm,
    StaffForm, VehicleForm, VoidPaymentForm, VehicleInspectionForm,
    InspectionDamageForm, InspectionPhotoForm, INSPECTION_CHECKLIST,
)
from .models import (
    Booking, Client, Expense, InspectionAuditLog, InspectionDamage,
    InspectionItem, InspectionPhoto, Owner, OwnerAgreement, Payment,
    Vehicle, VehicleInspection, VehicleInsurance, Notification,
)
from .services import (
    booking_conflicts,
    busy_vehicle_ids,
    notify_staff,
    sync_operational_notifications,
    vehicle_available,
)


def is_admin(user):
    return user.is_superuser or user.groups.filter(name='Administrator').exists()


def is_employee(user):
    return is_admin(user) or user.groups.filter(name='Employee').exists()


def role_required(check):
    """Let in only logged-in users who pass the check. Everyone else is refused."""
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not check(request.user):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def landing(request):
    return render(request, 'core/landing.html')


def _notification_payload(notification):
    return {
        'id': notification.pk,
        'type': notification.get_notification_type_display(),
        'title': notification.title,
        'message': notification.message,
        'target_url': notification.target_url,
        'read_url': reverse('mark_notification_read', args=[notification.pk]),
        'created_at': timezone.localtime(notification.created_at).isoformat(),
        'read': notification.is_read,
    }


@role_required(is_employee)
def notifications(request):
    if request.method != 'GET':
        return JsonResponse({'error': 'Method not allowed.'}, status=405)
    notification_qs = Notification.objects.filter(recipient=request.user)
    return JsonResponse({
        'notifications': [
            _notification_payload(notification)
            for notification in notification_qs[:20]
        ],
        'unread_count': notification_qs.filter(read_at__isnull=True).count(),
    })


@role_required(is_employee)
def mark_notification_read(request, pk):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed.'}, status=405)
    notification = get_object_or_404(
        Notification,
        pk=pk,
        recipient=request.user,
    )
    if notification.read_at is None:
        notification.read_at = timezone.now()
        notification.save(update_fields=['read_at'])
    return JsonResponse({
        'success': True,
        'unread_count': Notification.objects.filter(
            recipient=request.user,
            read_at__isnull=True,
        ).count(),
    })


@role_required(is_employee)
def mark_all_notifications_read(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed.'}, status=405)
    Notification.objects.filter(
        recipient=request.user,
        read_at__isnull=True,
    ).update(read_at=timezone.now())
    return JsonResponse({'success': True, 'unread_count': 0})


@login_required
def after_login(request):
    if is_admin(request.user):
        return redirect('admin_dashboard')
    return redirect('employee_dashboard')


@role_required(is_employee)
def employee_dashboard(request):
    now = timezone.now()
    today = timezone.localdate()
    sync_operational_notifications()

    active_bookings = Booking.objects.filter(status='active')
    available_vehicles = Vehicle.objects.exclude(id__in=busy_vehicle_ids(now))

    context = {
        'now': now,
        'total_vehicles': Vehicle.objects.count(),
        'available_vehicles': available_vehicles,
        'available_count': available_vehicles.count(),
        'leased_count': Vehicle.objects.filter(booking__status='active').distinct().count(),
        'returns_today': active_bookings.filter(expected_return__date=today).count(),
        'upcoming_returns': active_bookings.select_related('client', 'vehicle').order_by('expected_return')[:8],
        'recent_bookings': Booking.objects.select_related('client', 'vehicle').prefetch_related('payments').order_by('-collection_date')[:8],
        'notifications': Notification.objects.filter(recipient=request.user)[:8],
        'unread_notification_count': Notification.objects.filter(
            recipient=request.user,
            read_at__isnull=True,
        ).count(),
    }
    return render(request, 'core/employee_dashboard.html', context)


@role_required(is_admin)
def admin_dashboard(request):
    now = timezone.now()
    today = timezone.localdate()
    sync_operational_notifications()

    # Bookings that earn money this month (reserved and cancelled ones do not)
    month_bookings = list(
        Booking.objects.filter(
            status__in=['active', 'returned'],
            collection_date__year=today.year,
            collection_date__month=today.month,
        ).select_related('vehicle', 'client').prefetch_related('payments')
    )

    revenue = sum(b.amount for b in month_bookings)

    # Add up this month's bookings, revenue and days rented for each vehicle
    totals = {}
    for b in month_bookings:
        t = totals.setdefault(b.vehicle_id, {'bookings': 0, 'revenue': 0, 'days': 0})
        t['bookings'] += 1
        t['revenue'] += b.amount
        t['days'] += b.days

    # Add up this month's expenses for each vehicle
    expense_totals = {}
    for e in Expense.objects.filter(date__year=today.year, date__month=today.month):
        expense_totals[e.vehicle_id] = expense_totals.get(e.vehicle_id, 0) + e.amount
    expenses_total = sum(expense_totals.values())

    # One row for every vehicle, so a car with a monthly fee shows even with no bookings
    vehicle_rows = []
    owners_due = 0
    missing_agreements = 0
    unassigned_revenue = 0
    unassigned_expenses = 0

    for vehicle in Vehicle.objects.select_related('owner', 'owneragreement'):
        t = totals.get(vehicle.id, {'bookings': 0, 'revenue': 0, 'days': 0})
        spent = expense_totals.get(vehicle.id, 0)
        agreement = getattr(vehicle, 'owneragreement', None)

        owner_due = None
        net = None

        if agreement:
            owner_due = agreement.amount_due(t['revenue'], t['days'])
            net = t['revenue'] - owner_due - spent
            owners_due += owner_due
        elif vehicle.owner.is_business:
            owner_due = 0
            net = t['revenue'] - spent
        else:
            missing_agreements += 1
            unassigned_revenue += t['revenue']
            unassigned_expenses += spent

        vehicle_rows.append({
            'vehicle': vehicle,
            'bookings': t['bookings'],
            'revenue': t['revenue'],
            'owner_due': owner_due,
            'expenses': spent,
            'net': net,
        })

    vehicle_rows.sort(key=lambda r: r['revenue'], reverse=True)
    late_fees_total = sum(b.late_fee for b in month_bookings)
    car_wash_total = sum(b.car_wash_fee for b in month_bookings)
    net_profit = sum(r['net'] for r in vehicle_rows if r['net'] is not None) + late_fees_total + car_wash_total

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

    # Money owed and money received, on this month's bookings only
    owing = []
    outstanding = 0
    received = 0
    for b in month_bookings:
        received += b.amount_paid
        if b.balance > 0:
            owing.append({'booking': b, 'balance': b.balance})
            outstanding += b.balance
    owing.sort(key=lambda r: r['balance'], reverse=True)

    context = {
        'total_vehicles': Vehicle.objects.count(),
        'available_count': Vehicle.objects.exclude(id__in=busy_vehicle_ids(now)).count(),
        'leased_count': Vehicle.objects.filter(booking__status='active').distinct().count(),
        'revenue': revenue,
        'owners_due': owners_due,
        'expenses_total': expenses_total,
        'net_profit': net_profit,
        'missing_agreements': missing_agreements,
        'unassigned_revenue': unassigned_revenue,
        'unassigned_expenses': unassigned_expenses,
        'outstanding': outstanding,
        'owing': owing[:6],
        'owing_count': len(owing),
        'recent_expenses': Expense.objects.select_related('vehicle', 'recorded_by').order_by('-date', '-id')[:5],
        'month_name': today.strftime('%B %Y'),
        'car_wash_total': car_wash_total,
        'late_fees_total': late_fees_total,
        'vehicle_rows': vehicle_rows,
        'week_bars': week_bars,
        'received': received,
        'overdue': Booking.objects.filter(
            status='active', expected_return__lt=now
        ).select_related('client', 'vehicle'),
        'late_returns': Booking.objects.filter(
            status='returned', actual_return__gt=F('expected_return')
        ).select_related('client', 'vehicle').order_by('-actual_return')[:5],
        'notifications': Notification.objects.filter(recipient=request.user)[:8],
        'unread_notification_count': Notification.objects.filter(
            recipient=request.user,
            read_at__isnull=True,
        ).count(),
    }
    return render(request, 'core/admin_dashboard.html', context)


@role_required(is_employee)
def record_payment(request):
    if request.method == 'POST':
        form = PaymentForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                booking = Booking.objects.select_for_update().select_related('client', 'vehicle').get(
                    pk=form.cleaned_data['booking'].pk
                )
                list(booking.payments.select_for_update().filter(voided=False))
                amount = form.cleaned_data['amount']
                if amount > booking.balance:
                    form.add_error(
                        'amount',
                        f'This is more than the balance of KSh {booking.balance:,.0f}.',
                    )
                else:
                    payment = form.save(commit=False)
                    payment.booking = booking
                    payment.recorded_by = request.user
                    payment.save()
                    notify_staff(
                        'payment',
                        'Payment recorded',
                        f'KSh {payment.amount:,.0f} was recorded for '
                        f'{payment.booking.vehicle.registration_number}.',
                        f'payment-recorded:{payment.pk}',
                        reverse('payment_list'),
                    )
                    messages.success(
                        request,
                        f'Payment of KSh {payment.amount:,.0f} recorded for {payment.booking.client}.',
                    )
                    return redirect('after_login')
    else:
        form = PaymentForm(initial={'booking': request.GET.get('booking')})
    return render(request, 'core/record_payment.html', {'form': form})


@role_required(is_employee)
def record_return(request):
    if request.method == 'POST':
        form = ReturnForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                booking = Booking.objects.select_for_update().select_related('client', 'vehicle').get(
                    pk=form.cleaned_data['booking'].pk,
                    status='active',
                )
                booking.actual_return = form.cleaned_data['actual_return']
                booking.return_notes = form.cleaned_data['condition_notes']
                booking.late_fee = form.cleaned_data['late_fee'] or 0
                booking.status = 'returned'
                booking.save()
                notify_staff(
                    'return',
                    'Vehicle returned',
                    f'{booking.vehicle.registration_number} was returned by '
                    f'{booking.client.full_name}.',
                    f'booking-returned:{booking.pk}',
                    reverse('returns_list'),
                )
                if booking.returned_late:
                    messages.warning(
                        request,
                        f'{booking.vehicle} returned LATE by {booking.client}. Balance: KSh {booking.balance:,.0f}.',
                    )
                else:
                    messages.success(
                        request,
                        f'{booking.vehicle} returned by {booking.client}. Balance: KSh {booking.balance:,.0f}.',
                    )
                return redirect('after_login')
    else:
        form = ReturnForm()
    return render(request, 'core/record_return.html', {'form': form})


@role_required(is_employee)
def register_client(request):
    if request.method == 'POST':
        form = ClientForm(request.POST)
        if form.is_valid():
            client = form.save()
            messages.success(request, f'{client.full_name} registered. Now create their booking.')
            return redirect(f"{reverse('new_booking')}?client={client.pk}")
    else:
        form = ClientForm()
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': 'Register a client',
        'button': 'Save client',
    })


@role_required(is_employee)
def client_list(request):
    q = request.GET.get('q', '').strip()

    clients = Client.objects.annotate(booking_count=Count('booking'))
    if q:
        clients = clients.filter(
            Q(full_name__icontains=q)
            | Q(phone__icontains=q)
            | Q(id_number__icontains=q)
        )
    clients = clients.order_by('full_name')

    return render(request, 'core/client_list.html', {
        'clients': clients,
        'q': q,
    })


@role_required(is_employee)
def new_booking(request):
    if request.method == 'POST':
        form = BookingForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                booking = form.save(commit=False)
                Vehicle.objects.select_for_update().get(pk=booking.vehicle_id)
                if not vehicle_available(
                    booking.vehicle_id,
                    booking.collection_date,
                    booking.expected_return,
                ):
                    form.add_error(
                        'vehicle',
                        'This vehicle already has a reserved or active booking that overlaps these dates.',
                    )
                else:
                    if booking.collection_date <= timezone.now():
                        booking.status = 'active'
                    else:
                        booking.status = 'reserved'
                    booking.save()
                    notify_staff(
                        'booking',
                        'New booking created',
                        f'{booking.vehicle.registration_number} was booked for '
                        f'{booking.client.full_name}.',
                        f'booking-created:{booking.pk}',
                        reverse('booking_list'),
                    )
                    messages.success(
                        request,
                        f'Booking created: {booking.client} · {booking.vehicle} ({booking.get_status_display().lower()}).',
                    )
                    return redirect('after_login')
    else:
        form = BookingForm(initial={'client': request.GET.get('client')})
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': 'New booking',
        'button': 'Save booking',
    })


@role_required(is_admin)
def record_expense(request):
    if request.method == 'POST':
        form = ExpenseForm(request.POST)
        if form.is_valid():
            expense = form.save(commit=False)
            expense.recorded_by = request.user
            expense.save()
            messages.success(
                request,
                f'Expense of KSh {expense.amount:,.0f} recorded for {expense.vehicle}.',
            )
            return redirect('admin_dashboard')
    else:
        form = ExpenseForm()
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': 'Record an expense',
        'button': 'Save expense',
        'back_url': reverse('admin_dashboard'),
    })


@role_required(is_employee)
def vehicle_list(request):
    now = timezone.now()
    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')

    vehicles = Vehicle.objects.all()
    if q:
        vehicles = vehicles.filter(
            Q(registration_number__icontains=q)
            | Q(make__icontains=q)
            | Q(model_name__icontains=q)
        )
    vehicles = vehicles.order_by('make', 'model_name')

    active_by_vehicle = {
        b.vehicle_id: b
        for b in Booking.objects.filter(status='active').select_related('client')
    }
    busy_ids = set(busy_vehicle_ids(now))

    rows = []
    for vehicle in vehicles:
        booking = active_by_vehicle.get(vehicle.id)
        if booking:
            state = 'leased'
        elif vehicle.id in busy_ids:
            state = 'reserved'
        else:
            state = 'available'
        if status and status != state:
            continue
        rows.append({'vehicle': vehicle, 'state': state, 'booking': booking})

    return render(request, 'core/vehicle_list.html', {
        'is_admin': is_admin(request.user),
        'rows': rows,
        'q': q,
        'status': status,
        'statuses': [('', 'All'), ('available', 'Available'), ('leased', 'Leased'), ('reserved', 'Reserved')],
    })


@role_required(is_employee)
def booking_list(request):
    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')

    bookings = Booking.objects.select_related('client', 'vehicle').prefetch_related(
        'payments', 'inspections'
    )
    if status in ('active', 'reserved', 'returned', 'cancelled'):
        bookings = bookings.filter(status=status)
    else:
        status = ''
    if q:
        bookings = bookings.filter(
            Q(client__full_name__icontains=q)
            | Q(vehicle__registration_number__icontains=q)
            | Q(vehicle__make__icontains=q)
            | Q(vehicle__model_name__icontains=q)
        )
    bookings = bookings.order_by('-collection_date')

    return render(request, 'core/booking_list.html', {
        'is_admin': is_admin(request.user),
        'bookings': bookings,
        'q': q,
        'status': status,
        'statuses': [('', 'All'), ('active', 'Active'), ('reserved', 'Reserved'), ('returned', 'Returned'), ('cancelled', 'Cancelled')],
    })


@role_required(is_employee)
def payment_list(request):
    q = request.GET.get('q', '').strip()

    payments = Payment.objects.select_related('booking__client', 'booking__vehicle', 'recorded_by')
    if q:
        payments = payments.filter(
            Q(booking__client__full_name__icontains=q)
            | Q(booking__vehicle__registration_number__icontains=q)
            | Q(reference__icontains=q)
        )
    payments = payments.order_by('-paid_on')[:200]

    return render(request, 'core/payment_list.html', {
        'payments': payments,
        'q': q,
        'is_admin': is_admin(request.user),
    })


@role_required(is_employee)
def returns_list(request):
    to_return = Booking.objects.filter(status='active').select_related('client', 'vehicle').order_by('expected_return')
    to_collect = Booking.objects.filter(status='reserved').select_related('client', 'vehicle').order_by('collection_date')
    recent_returns = (
        Booking.objects.filter(status='returned')
        .select_related('client', 'vehicle')
        .order_by('-actual_return')[:10]
    )
    return render(request, 'core/returns_list.html', {
        'now': timezone.now(),
        'to_return': to_return,
        'to_collect': to_collect,
        'recent_returns': recent_returns,
    })


@role_required(is_employee)
def pick_up_booking(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related('client', 'vehicle'), pk=pk, status='reserved'
    )
    error = None

    if request.method == 'POST':
        with transaction.atomic():
            booking = Booking.objects.select_for_update().select_related('client', 'vehicle').get(
                pk=pk,
                status='reserved',
            )
            Vehicle.objects.select_for_update().get(pk=booking.vehicle_id)
            conflict = booking_conflicts(
                booking.vehicle_id,
                booking.collection_date,
                booking.expected_return,
                exclude_pk=booking.pk,
            ).exclude(pk=booking.pk).first()
            if conflict:
                error = (
                    f'{booking.vehicle} conflicts with another reserved or active booking '
                    f'for {conflict.client}.'
                )
            else:
                booking.status = 'active'
                booking.save()
                notify_staff(
                    'booking',
                    'Vehicle collected',
                    f'{booking.vehicle.registration_number} was collected for '
                    f'{booking.client.full_name}.',
                    f'booking-picked-up:{booking.pk}',
                    reverse('booking_list'),
                )
                messages.success(
                    request,
                    f'{booking.client} collected {booking.vehicle}. Booking is now active.',
                )
                return redirect('returns_list')

    return render(request, 'core/pick_up.html', {'booking': booking, 'error': error})


@role_required(is_employee)
def cancel_booking(request, pk):
    booking = get_object_or_404(Booking.objects.prefetch_related('payments'), pk=pk, status='reserved')
    if request.method == 'POST':
        with transaction.atomic():
            booking = Booking.objects.select_for_update().prefetch_related('payments').get(
                pk=pk,
                status='reserved',
            )
            booking.status = 'cancelled'
            booking.save()
            notify_staff(
                'booking',
                'Booking cancelled',
                f'{booking.vehicle.registration_number} booking for '
                f'{booking.client.full_name} was cancelled.',
                f'booking-cancelled:{booking.pk}',
                reverse('booking_list'),
            )
        if booking.amount_paid > 0:
            messages.warning(
                request,
                f'Reservation for {booking.client} cancelled. KSh {booking.amount_paid:,.0f} was already paid '
                'and is not refundable. The payment stays on record.',
            )
        else:
            messages.success(request, f'Reservation for {booking.client} cancelled.')
    return redirect('returns_list')


@role_required(is_admin)
def register_vehicle(request):
    if request.method == 'POST':
        form = VehicleForm(request.POST)
        if form.is_valid():
            vehicle = form.save()
            messages.success(request, f'{vehicle} registered.')
            return redirect('vehicle_list')
    else:
        form = VehicleForm()
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': 'Register a vehicle',
        'button': 'Save vehicle',
        'back_url': reverse('vehicle_list'),
    })


@role_required(is_admin)
def owner_list(request):
    vehicles_by_owner = {}
    for vehicle in Vehicle.objects.select_related('owneragreement').order_by('registration_number'):
        vehicles_by_owner.setdefault(vehicle.owner_id, []).append({
            'vehicle': vehicle,
            'agreement': getattr(vehicle, 'owneragreement', None),
        })

    owners = [
        {'owner': owner, 'vehicles': vehicles_by_owner.get(owner.id, [])}
        for owner in Owner.objects.order_by('full_name')
    ]
    return render(request, 'core/owner_list.html', {'owners': owners})


@role_required(is_admin)
def register_owner(request):
    OwnerForm = modelform_factory(Owner, fields=['full_name', 'phone', 'is_business'])
    if request.method == 'POST':
        form = OwnerForm(request.POST)
        if form.is_valid():
            owner = form.save()
            messages.success(request, f'{owner} registered.')
            return redirect('owner_list')
    else:
        form = OwnerForm()
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': 'Register an owner',
        'button': 'Save owner',
        'back_url': reverse('owner_list'),
    })


@role_required(is_admin)
def edit_agreement(request, pk):
    vehicle = get_object_or_404(Vehicle, pk=pk)
    agreement = OwnerAgreement.objects.filter(vehicle=vehicle).first()

    AgreementForm = modelform_factory(
        OwnerAgreement,
        fields=['basis', 'rate'],
        labels={'basis': 'How is the owner paid?', 'rate': 'Rate'},
        help_texts={'rate': 'KSh per day rented, KSh per month, or % of rental income, depending on the choice above'},
    )
    if request.method == 'POST':
        form = AgreementForm(request.POST, instance=agreement)
        if form.is_valid():
            saved = form.save(commit=False)
            saved.vehicle = vehicle
            saved.save()
            messages.success(request, f'Agreement saved for {vehicle}.')
            return redirect('owner_list')
    else:
        form = AgreementForm(instance=agreement)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Owner agreement: {vehicle} ({vehicle.owner})',
        'button': 'Save agreement',
        'back_url': reverse('owner_list'),
    })


User = get_user_model()


DEVELOPER_USERNAMES = ['marylah']  # shown as Developer on the Staff page; access is unchanged


def role_of(user):
    if user.username in DEVELOPER_USERNAMES:
        return 'Developer (full access)'
    if user.is_superuser:
        return 'Administrator'
    names = [g.name for g in user.groups.all()]
    if 'Administrator' in names:
        return 'Administrator'
    if 'Employee' in names:
        return 'Employee'
    return 'No role'


@role_required(is_admin)
def staff_list(request):
    people = [
        {'user': u, 'role': role_of(u), 'is_me': u.pk == request.user.pk}
        for u in User.objects.prefetch_related('groups').order_by('-is_active', 'username')
    ]
    return render(request, 'core/staff_list.html', {'people': people})


@role_required(is_admin)
def register_staff(request):
    if request.method == 'POST':
        form = StaffForm(request.POST)
        if form.is_valid():
            user = form.save()
            group, _ = Group.objects.get_or_create(name=form.cleaned_data['role'])
            user.groups.add(group)
            messages.success(
                request,
                f'{user.get_full_name()} added as {form.cleaned_data["role"]}. Username: {user.username}.',
            )
            return redirect('staff_list')
    else:
        form = StaffForm()
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': 'Add a staff member',
        'button': 'Create account',
        'back_url': reverse('staff_list'),
    })


@role_required(is_admin)
def toggle_staff(request, pk):
    person = get_object_or_404(User, pk=pk)
    if request.method == 'POST':
        if person.pk == request.user.pk:
            messages.error(request, 'You cannot deactivate your own account.')
        elif person.is_superuser:
            messages.error(request, 'Superuser accounts can only be changed from the Django admin.')
        else:
            person.is_active = not person.is_active
            person.save()
            state = 'reactivated' if person.is_active else 'deactivated. They can no longer log in'
            messages.success(request, f'{person.get_full_name() or person.username} {state}.')
    return redirect('staff_list')


@role_required(is_admin)
def reset_staff_password(request, pk):
    person = get_object_or_404(User, pk=pk)
    if request.method == 'POST':
        form = SetPasswordForm(person, request.POST)
        if form.is_valid():
            form.save()
            if person.pk == request.user.pk:
                update_session_auth_hash(request, person)
            messages.success(request, f'Password changed for {person.get_full_name() or person.username}.')
            return redirect('staff_list')
    else:
        form = SetPasswordForm(person)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Reset password: {person.username}',
        'button': 'Save new password',
        'back_url': reverse('staff_list'),
    })


def parse_month(raw):
    """Turn '2026-12' into the first day of that month. Anything else gives this month."""
    today = timezone.localdate()
    try:
        year, month = (int(part) for part in raw.split('-'))
        return today.replace(year=year, month=month, day=1)
    except ValueError:
        return today.replace(day=1)


def build_report(first):
    year, month = first.year, first.month

    # Bookings that earn money in this month (by the month the rental started)
    month_bookings = Booking.objects.filter(
        status__in=['active', 'returned'],
        collection_date__year=year,
        collection_date__month=month,
    )
    totals = {}
    for b in month_bookings:
        t = totals.setdefault(b.vehicle_id, {'bookings': 0, 'revenue': 0, 'days': 0})
        t['bookings'] += 1
        t['revenue'] += b.amount
        t['days'] += b.days
    revenue = sum(t['revenue'] for t in totals.values())

    expenses = list(
        Expense.objects.filter(date__year=year, date__month=month)
        .select_related('vehicle').order_by('date', 'id')
    )
    expense_totals = {}
    for e in expenses:
        expense_totals[e.vehicle_id] = expense_totals.get(e.vehicle_id, 0) + e.amount
    expenses_total = sum(expense_totals.values())

    vehicle_rows = []
    owners = {}
    owners_due = 0
    missing_agreements = 0
    unassigned_revenue = 0
    unassigned_expenses = 0

    for vehicle in Vehicle.objects.select_related('owner', 'owneragreement').order_by('registration_number'):
        t = totals.get(vehicle.id, {'bookings': 0, 'revenue': 0, 'days': 0})
        spent = expense_totals.get(vehicle.id, 0)
        agreement = getattr(vehicle, 'owneragreement', None)

        owner_due = None
        net = None
        if agreement:
            owner_due = agreement.amount_due(t['revenue'], t['days'])
            net = t['revenue'] - owner_due - spent
            owners_due += owner_due
        elif vehicle.owner.is_business:
            owner_due = 0
            net = t['revenue'] - spent
        else:
            missing_agreements += 1
            unassigned_revenue += t['revenue']
            unassigned_expenses += spent

        vehicle_rows.append({
            'vehicle': vehicle,
            'bookings': t['bookings'],
            'revenue': t['revenue'],
            'owner_due': owner_due,
            'expenses': spent,
            'net': net,
        })

    net_profit = sum(r['net'] for r in vehicle_rows if r['net'] is not None)

    # Late fees for extra hours and car wash fees belong to the business, not the owners
    late_fees_total = sum(b.late_fee for b in month_bookings)
    car_wash_total = sum(b.car_wash_fee for b in month_bookings)
    net_profit += late_fees_total + car_wash_total

    late_rows = [
        b for b in Booking.objects.filter(
            status='returned',
            collection_date__year=year,
            collection_date__month=month,
        ).select_related('client', 'vehicle').order_by('-actual_return')
        if b.returned_late or b.late_fee > 0
    ]
    late_day_total = sum(b.late_day_charge for b in late_rows)
    late_total = late_day_total + late_fees_total

    # Money actually received in this month's bookings, by payment method
    by_method = {}
    for p in Payment.objects.filter(booking__in=month_bookings, voided=False):
        label = p.get_method_display()
        by_method[label] = by_method.get(label, 0) + p.amount
    collected = sum(by_method.values())

    return {
        'month_name': first.strftime('%B %Y'),
        'month_value': first.strftime('%Y-%m'),
        'prev_value': (first - timedelta(days=1)).replace(day=1).strftime('%Y-%m'),
        'next_value': (first + timedelta(days=32)).replace(day=1).strftime('%Y-%m'),
        'revenue': revenue,
        'owners_due': owners_due,
        'expenses_total': expenses_total,
        'net_profit': net_profit,
        'collected': collected,
        'late_rows': late_rows,
        'late_total': late_total,
        'car_wash_total': car_wash_total,
        'late_day_total': late_day_total,
        'late_fees_total': late_fees_total,
        'by_method': sorted(by_method.items()),
        'vehicle_rows': vehicle_rows,
        'owner_rows': sorted(owners.values(), key=lambda o: o['owner'].full_name),
        'expenses': expenses,
        'missing_agreements': missing_agreements,
        'unassigned_revenue': unassigned_revenue,
        'unassigned_expenses': unassigned_expenses,
    }


@role_required(is_admin)
def reports(request):
    first = parse_month(request.GET.get('month', ''))
    return render(request, 'core/reports.html', build_report(first))


@role_required(is_admin)
def report_csv(request):
    first = parse_month(request.GET.get('month', ''))
    data = build_report(first)

    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = f'attachment; filename="report-{data["month_value"]}.csv"'
    writer = csv.writer(response)
    writer.writerow(['Vehicle performance', data['month_name']])
    writer.writerow(['Vehicle', 'Owner', 'Bookings', 'Revenue', 'Owner amount due', 'Expenses', 'Profit'])
    for r in data['vehicle_rows']:
        v = r['vehicle']
        writer.writerow([
            f'{v.registration_number} {v.make} {v.model_name}',
            v.owner.full_name,
            r['bookings'],
            r['revenue'],
            '' if r['owner_due'] is None else r['owner_due'],
            r['expenses'],
            '' if r['net'] is None else r['net'],
        ])
    writer.writerow(['Total', '', '', data['revenue'], data['owners_due'], data['expenses_total'], data['net_profit']])
    writer.writerow([])
    writer.writerow(['Summary', data['month_name']])
    writer.writerow(['Rental revenue', data['revenue']])
    writer.writerow(['Car wash fees', data['car_wash_total']])
    writer.writerow(['Rental + car wash', data['revenue'] + data['car_wash_total']])
    writer.writerow(['Late fees for extra hours', data['late_fees_total']])
    writer.writerow(['Late charges', data['late_total']])
    writer.writerow(['Expenses', data['expenses_total']])
    writer.writerow(['Money collected', data['collected']])
    writer.writerow(['Net profit', data['net_profit']])
    writer.writerow([])
    writer.writerow(['Owner amounts due'])
    writer.writerow(['Owner', 'Vehicles', 'Amount due'])
    for o in data['owner_rows']:
        writer.writerow([o['owner'].full_name, o['vehicles'], o['due']])
    writer.writerow([])
    writer.writerow(['Payments collected by method'])
    writer.writerow(['Method', 'Amount'])
    for method, amount in data['by_method']:
        writer.writerow([method, amount])
    writer.writerow(['Total', data['collected']])
    return response


@role_required(is_employee)
def edit_client(request, pk):
    client = get_object_or_404(Client, pk=pk)
    if request.method == 'POST':
        form = ClientForm(request.POST, instance=client)
        if form.is_valid():
            form.save()
            messages.success(request, f'{client.full_name} updated.')
            return redirect('client_list')
    else:
        form = ClientForm(instance=client)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Edit client: {client.full_name}',
        'button': 'Save changes',
        'back_url': reverse('client_list'),
    })


@role_required(is_admin)
def edit_booking(request, pk):
    booking = get_object_or_404(Booking, pk=pk, status__in=['reserved', 'active'])
    if request.method == 'POST':
        form = BookingForm(request.POST, instance=booking)
        if form.is_valid():
            with transaction.atomic():
                locked_booking = Booking.objects.select_for_update().select_related('client', 'vehicle').get(pk=booking.pk)
                Vehicle.objects.select_for_update().get(pk=form.cleaned_data['vehicle'].pk)
                if not vehicle_available(
                    form.cleaned_data['vehicle'].pk,
                    form.cleaned_data['collection_date'],
                    form.cleaned_data['expected_return'],
                    exclude_pk=locked_booking.pk,
                ):
                    form.add_error(
                        'vehicle',
                        'This vehicle already has a reserved or active booking that overlaps these dates.',
                    )
                else:
                    updated = form.save()
                    notify_staff(
                        'booking',
                        'Booking updated',
                        f'{updated.vehicle.registration_number} booking for '
                        f'{updated.client.full_name} was updated.',
                        f'booking-updated:{updated.pk}:{timezone.localdate().isoformat()}',
                        reverse('booking_list'),
                    )
                    messages.success(request, f'Booking updated: {updated.client} · {updated.vehicle}.')
                    return redirect('booking_list')
    else:
        form = BookingForm(instance=booking)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Edit booking: {booking.client} · {booking.vehicle}',
        'button': 'Save changes',
        'back_url': reverse('booking_list'),
    })


@role_required(is_employee)
def search(request):
    q = request.GET.get('q', '').strip()
    clients = []
    vehicles = []
    bookings = []
    if q:
        clients = Client.objects.filter(
            Q(full_name__icontains=q) | Q(phone__icontains=q) | Q(id_number__icontains=q)
        ).order_by('full_name')[:20]
        vehicles = Vehicle.objects.filter(
            Q(registration_number__icontains=q) | Q(make__icontains=q) | Q(model_name__icontains=q)
        ).order_by('make', 'model_name')[:20]
        bookings = Booking.objects.select_related('client', 'vehicle').filter(
            Q(client__full_name__icontains=q)
            | Q(vehicle__registration_number__icontains=q)
            | Q(vehicle__make__icontains=q)
            | Q(vehicle__model_name__icontains=q)
        ).order_by('-collection_date')[:20]
    return render(request, 'core/search_results.html', {
        'q': q,
        'clients': clients,
        'vehicles': vehicles,
        'bookings': bookings,
    })


@role_required(is_employee)
def help_page(request):
    return render(request, 'core/help.html', {'is_admin': is_admin(request.user)})


@role_required(is_admin)
def edit_vehicle(request, pk):
    vehicle = get_object_or_404(Vehicle, pk=pk)
    if request.method == 'POST':
        form = VehicleForm(request.POST, instance=vehicle)
        if form.is_valid():
            form.save()
            messages.success(request, f'{vehicle} updated.')
            return redirect('vehicle_list')
    else:
        form = VehicleForm(instance=vehicle)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Edit vehicle: {vehicle}',
        'button': 'Save changes',
        'back_url': reverse('vehicle_list'),
    })


@role_required(is_admin)
def edit_owner(request, pk):
    owner = get_object_or_404(Owner, pk=pk)
    OwnerForm = modelform_factory(Owner, fields=['full_name', 'phone', 'is_business'])
    if request.method == 'POST':
        form = OwnerForm(request.POST, instance=owner)
        if form.is_valid():
            form.save()
            messages.success(request, f'{owner} updated.')
            return redirect('owner_list')
    else:
        form = OwnerForm(instance=owner)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Edit owner: {owner}',
        'button': 'Save changes',
        'back_url': reverse('owner_list'),
    })


@role_required(is_admin)
def expense_list(request):
    expenses = Expense.objects.select_related('vehicle', 'recorded_by').order_by('-date', '-id')[:200]
    return render(request, 'core/expense_list.html', {'expenses': expenses})


@role_required(is_admin)
def edit_expense(request, pk):
    expense = get_object_or_404(Expense, pk=pk)
    if request.method == 'POST':
        form = ExpenseForm(request.POST, instance=expense)
        if form.is_valid():
            form.save()
            messages.success(request, 'Expense updated.')
            return redirect('expense_list')
    else:
        form = ExpenseForm(instance=expense)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Edit expense: {expense.vehicle}',
        'button': 'Save changes',
        'back_url': reverse('expense_list'),
    })


@role_required(is_admin)
def delete_expense(request, pk):
    expense = get_object_or_404(Expense, pk=pk)
    if request.method == 'POST':
        expense.delete()
        messages.success(request, 'Expense deleted.')
    return redirect('expense_list')


@role_required(is_admin)
def void_payment(request, pk):
    payment = get_object_or_404(
        Payment.objects.select_related('booking__client', 'booking__vehicle'), pk=pk, voided=False
    )
    if request.method == 'POST':
        form = VoidPaymentForm(request.POST)
        if form.is_valid():
            with transaction.atomic():
                payment = Payment.objects.select_for_update().select_related(
                    'booking__client', 'booking__vehicle'
                ).get(pk=pk, voided=False)
                payment.voided = True
                payment.void_reason = form.cleaned_data['reason']
                payment.voided_by = request.user
                payment.voided_at = timezone.now()
                payment.save()
                notify_staff(
                    'payment',
                    'Payment voided',
                    f'KSh {payment.amount:,.0f} for '
                    f'{payment.booking.vehicle.registration_number} was voided.',
                    f'payment-voided:{payment.pk}',
                    reverse('payment_list'),
                )
                messages.success(
                    request,
                    f'Payment of KSh {payment.amount:,.0f} from {payment.booking.client} voided.',
                )
                return redirect('payment_list')
    else:
        form = VoidPaymentForm()
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Void payment: KSh {payment.amount:,.0f} · {payment.booking.client}',
        'button': 'Void this payment',
        'back_url': reverse('payment_list'),
    })


@role_required(is_admin)
def cancel_active_booking(request, pk):
    booking = get_object_or_404(Booking.objects.prefetch_related('payments'), pk=pk, status='active')
    if request.method == 'POST':
        with transaction.atomic():
            booking = Booking.objects.select_for_update().prefetch_related('payments').get(
                pk=pk,
                status='active',
            )
            booking.status = 'cancelled'
            booking.save()
            notify_staff(
                'booking',
                'Active booking cancelled',
                f'{booking.vehicle.registration_number} booking for '
                f'{booking.client.full_name} was cancelled.',
                f'active-booking-cancelled:{booking.pk}',
                reverse('booking_list'),
            )
        if booking.amount_paid > 0:
            messages.warning(
                request,
                f'Booking for {booking.client} cancelled. Payments of KSh {booking.amount_paid:,.0f} stay on record. '
                'If they were taken in error, void them on the Payments page.',
            )
        else:
            messages.success(request, f'Booking for {booking.client} cancelled.')
    return redirect('booking_list')


@role_required(is_admin)
def change_staff_role(request, pk):
    person = get_object_or_404(User, pk=pk)
    if person.pk == request.user.pk or person.is_superuser:
        messages.error(request, 'You cannot change the role of your own account or of a superuser.')
        return redirect('staff_list')

    current = role_of(person)
    if request.method == 'POST':
        form = RoleForm(request.POST)
        if form.is_valid():
            person.groups.remove(*Group.objects.filter(name__in=['Employee', 'Administrator']))
            group, _ = Group.objects.get_or_create(name=form.cleaned_data['role'])
            person.groups.add(group)
            messages.success(
                request,
                f'{person.get_full_name() or person.username} is now an {form.cleaned_data["role"]}.',
            )
            return redirect('staff_list')
    else:
        form = RoleForm(initial={'role': current if current in ('Employee', 'Administrator') else 'Employee'})
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Change role: {person.username}',
        'button': 'Save role',
        'back_url': reverse('staff_list'),
    })


def _inspection_context(inspection):
    previous = None
    if inspection.inspection_type == 'post_hire':
        previous = VehicleInspection.objects.filter(
            booking=inspection.booking,
            inspection_type='pre_hire',
        ).prefetch_related('items', 'damages').first()

    current_items = {item.name: item for item in inspection.items.all()}
    previous_items = {item.name: item for item in previous.items.all()} if previous else {}
    comparison = []
    for category, names in INSPECTION_CHECKLIST.items():
        for name in names:
            comparison.append({
                'category': category,
                'name': name,
                'previous': previous_items.get(name),
                'current': current_items.get(name),
            })
    previous_damage = set(
        (d.location.lower(), d.description.lower())
        for d in previous.damages.all()
    ) if previous else set()
    damage_comparison = []
    for damage in inspection.damages.all():
        key = (damage.location.lower(), damage.description.lower())
        damage_comparison.append({
            'damage': damage,
            'existing': key in previous_damage,
        })
    return {
        'previous': previous,
        'comparison': comparison,
        'damage_comparison': damage_comparison,
    }


def _save_checklist(inspection, post_data):
    for category, names in INSPECTION_CHECKLIST.items():
        for name in names:
            key = f"item_{category}_{slugify(name)}"
            condition = post_data.get(key)
            if condition not in ('good', 'minor', 'major', 'na'):
                raise ValidationError(
                    f'A checklist condition is required for {name}.'
                )
            item, _ = InspectionItem.objects.update_or_create(
                inspection=inspection,
                category=category,
                name=name,
                defaults={
                    'condition': condition,
                    'notes': post_data.get(f"{key}_notes", '').strip(),
                },
            )


def _log_inspection(inspection, user, action, details=''):
    InspectionAuditLog.objects.create(
        inspection=inspection,
        user=user,
        action=action,
        details=details,
    )


@role_required(is_employee)
def inspection_booking_info(request, pk):
    booking = get_object_or_404(
        Booking.objects.select_related('client', 'vehicle'),
        pk=pk,
    )
    return JsonResponse({
        'vehicle_id': booking.vehicle_id,
        'vehicle_registration': booking.vehicle.registration_number,
        'vehicle_make': booking.vehicle.make,
        'vehicle_model': booking.vehicle.model_name,
        'customer_name': booking.client.full_name,
    })


@role_required(is_employee)
def inspection_dashboard(request):
    inspections = VehicleInspection.objects.select_related(
        'booking__client', 'vehicle', 'inspector'
    ).prefetch_related('damages')

    q = request.GET.get('q', '').strip()
    inspection_type = request.GET.get('type', '')
    status = request.GET.get('status', '')
    condition = request.GET.get('condition', '')
    date = request.GET.get('date', '')
    if q:
        inspections = inspections.filter(
            Q(reference__icontains=q)
            | Q(vehicle__registration_number__icontains=q)
            | Q(vehicle__make__icontains=q)
            | Q(vehicle__model_name__icontains=q)
            | Q(booking__client__full_name__icontains=q)
            | Q(booking_id__icontains=q)
        )
    if inspection_type in ('pre_hire', 'post_hire'):
        inspections = inspections.filter(inspection_type=inspection_type)
    if status in ('pending', 'in_progress', 'completed', 'requires_review', 'approved'):
        inspections = inspections.filter(status=status)
    if condition in ('excellent', 'good', 'fair', 'poor'):
        inspections = inspections.filter(overall_condition=condition)
    if date:
        inspections = inspections.filter(inspection_date__date=date)

    inspections = inspections.order_by('-inspection_date', '-pk')
    paginator = Paginator(inspections, 20)
    page = paginator.get_page(request.GET.get('page'))
    context = {
        'page_obj': page,
        'inspections': page.object_list,
        'q': q,
        'type': inspection_type,
        'status': status,
        'condition': condition,
        'date': date,
        'is_admin': is_admin(request.user),
        'total_inspections': VehicleInspection.objects.count(),
        'pending_inspections': VehicleInspection.objects.filter(status__in=['pending', 'in_progress']).count(),
        'completed_inspections': VehicleInspection.objects.filter(status='completed').count(),
        'vehicles_requiring_attention': VehicleInspection.objects.filter(
            status__in=['requires_review', 'approved'],
            items__condition__in=['minor', 'major'],
        ).values('vehicle').distinct().count(),
        'reported_damage': VehicleInspection.objects.filter(damages__isnull=False).distinct().count(),
    }
    return render(request, 'core/inspection_dashboard.html', context)


@role_required(is_employee)
def create_inspection(request):
    DamageSet = modelformset_factory(
        InspectionDamage,
        form=InspectionDamageForm,
        extra=3,
        can_delete=True,
    )
    booking_id = request.GET.get('booking')
    vehicle_id = request.GET.get('vehicle')
    initial = {}
    if booking_id:
        booking = Booking.objects.filter(pk=booking_id).select_related('client', 'vehicle').first()
        if booking:
            initial.update({
                'booking': booking,
                'vehicle': booking.vehicle,
            })
    elif vehicle_id:
        vehicle = Vehicle.objects.filter(pk=vehicle_id).first()
        if vehicle:
            initial['vehicle'] = vehicle

    if request.method == 'POST':
        form = VehicleInspectionForm(request.POST)
        damage_formset = DamageSet(request.POST, prefix='damage')
        if form.is_valid() and damage_formset.is_valid():
            try:
                missing = []
                for category, names in INSPECTION_CHECKLIST.items():
                    for name in names:
                        key = f"item_{category}_{slugify(name)}"
                        if request.POST.get(key) not in ('good', 'minor', 'major', 'na'):
                            missing.append(name)
                if missing:
                    raise ValidationError(
                        f"Complete every checklist item. Missing: {', '.join(missing[:5])}"
                    )
                with transaction.atomic():
                    inspection = form.save(commit=False)
                    inspection.inspector = request.user
                    inspection.save()
                    _save_checklist(inspection, request.POST)
                    has_new_damage = False
                    damage_descriptions = request.POST.getlist('damage_description')
                    damage_locations = request.POST.getlist('damage_location')
                    damage_severities = request.POST.getlist('damage_severity')
                    existed_values = set(request.POST.getlist('damage_existed'))
                    new_values = set(request.POST.getlist('damage_new'))
                    damage_remarks = request.POST.getlist('damage_remarks')
                    for index, description in enumerate(damage_descriptions):
                        description = description.strip()
                        if not description:
                            continue
                        damage = InspectionDamage.objects.create(
                            inspection=inspection,
                            description=description,
                            location=damage_locations[index].strip() if index < len(damage_locations) else '',
                            severity=damage_severities[index] if index < len(damage_severities) else 'minor',
                            existed_before_rental=str(index) in existed_values,
                            newly_identified=str(index) in new_values,
                            remarks=damage_remarks[index].strip() if index < len(damage_remarks) else '',
                        )
                        has_new_damage = has_new_damage or damage.newly_identified
                    if has_new_damage:
                        inspection.status = 'requires_review'
                        inspection.save(update_fields=['status', 'updated_at'])
                    for uploaded in request.FILES.getlist('photos'):
                        category = request.POST.get('photo_category', 'additional')
                        description = request.POST.get('photo_description', '').strip()
                        photo = InspectionPhoto(
                            inspection=inspection,
                            image=uploaded,
                            category=category,
                            description=description,
                            uploaded_by=request.user,
                        )
                        try:
                            photo.full_clean()
                        except ValidationError as exc:
                            raise ValidationError(exc)
                        if uploaded.size > 10 * 1024 * 1024:
                            raise ValidationError('Photographs must be 10 MB or smaller.')
                        if getattr(uploaded, 'content_type', None) not in (
                            'image/jpeg', 'image/png', 'image/webp'
                        ):
                            raise ValidationError('Upload a JPEG, PNG or WebP photograph.')
                        photo.save()
                    _log_inspection(
                        inspection,
                        request.user,
                        'created',
                        f"Created {inspection.get_inspection_type_display()}.",
                    )
                    notify_staff(
                        'inspection',
                        'Inspection submitted',
                        f'{inspection.reference} was submitted for '
                        f'{inspection.vehicle.registration_number}.',
                        f'inspection-created:{inspection.pk}',
                        reverse('inspection_detail', args=[inspection.pk]),
                    )
                    messages.success(
                        request,
                        f'Inspection {inspection.reference} saved.',
                    )
                    return redirect('inspection_detail', pk=inspection.pk)
            except ValidationError as exc:
                form.add_error(None, exc)
    else:
        form = VehicleInspectionForm(initial=initial)
        damage_formset = DamageSet(prefix='damage', queryset=InspectionDamage.objects.none())

    return render(request, 'core/inspection_form.html', {
        'form': form,
        'damage_formset': damage_formset,
        'checklist': INSPECTION_CHECKLIST,
        'title': 'Create vehicle inspection',
        'photo_category_choices': InspectionPhoto.CATEGORY_CHOICES,
    })


@role_required(is_employee)
def edit_inspection(request, pk):
    inspection = get_object_or_404(
        VehicleInspection.objects.select_related('booking', 'vehicle'),
        pk=pk,
    )
    if inspection.is_locked:
        messages.error(request, 'Approved inspection records cannot be altered.')
        return redirect('inspection_detail', pk=inspection.pk)

    if request.method == 'POST':
        form = VehicleInspectionForm(request.POST, instance=inspection)
        if form.is_valid():
            try:
                missing = []
                for category, names in INSPECTION_CHECKLIST.items():
                    for name in names:
                        key = f"item_{category}_{slugify(name)}"
                        if request.POST.get(key) not in ('good', 'minor', 'major', 'na'):
                            missing.append(name)
                if missing:
                    raise ValidationError(
                        f"Complete every checklist item. Missing: {', '.join(missing[:5])}"
                    )
                with transaction.atomic():
                    inspection = form.save()
                    _save_checklist(inspection, request.POST)
                    damage_ids = request.POST.getlist('damage_ids')
                    damage_descriptions = request.POST.getlist('damage_description')
                    damage_locations = request.POST.getlist('damage_location')
                    damage_severities = request.POST.getlist('damage_severity')
                    existed_values = set(request.POST.getlist('damage_existed'))
                    new_values = set(request.POST.getlist('damage_new'))
                    remarks = request.POST.getlist('damage_remarks')
                    inspection.damages.all().delete()
                    for index, description in enumerate(damage_descriptions):
                        description = description.strip()
                        if not description:
                            continue
                        InspectionDamage.objects.create(
                            inspection=inspection,
                            description=description,
                            location=damage_locations[index].strip() if index < len(damage_locations) else '',
                            severity=damage_severities[index] if index < len(damage_severities) else 'minor',
                            existed_before_rental=str(index) in existed_values,
                            newly_identified=str(index) in new_values,
                            remarks=remarks[index].strip() if index < len(remarks) else '',
                        )
                    for uploaded in request.FILES.getlist('photos'):
                        photo = InspectionPhoto(
                            inspection=inspection,
                            image=uploaded,
                            category=request.POST.get('photo_category', 'additional'),
                            description=request.POST.get('photo_description', '').strip(),
                            uploaded_by=request.user,
                        )
                        if uploaded.size > 10 * 1024 * 1024:
                            raise ValidationError('Photographs must be 10 MB or smaller.')
                        if getattr(uploaded, 'content_type', None) not in (
                            'image/jpeg', 'image/png', 'image/webp'
                        ):
                            raise ValidationError('Upload a JPEG, PNG or WebP photograph.')
                        photo.full_clean()
                        photo.save()
                    _log_inspection(inspection, request.user, 'edited', 'Inspection details or checklist updated.')
                    notify_staff(
                        'inspection',
                        'Inspection updated',
                        f'{inspection.reference} was updated.',
                        f'inspection-edited:{inspection.pk}:{inspection.updated_at.isoformat()}',
                        reverse('inspection_detail', args=[inspection.pk]),
                    )
                    messages.success(request, f'Inspection {inspection.reference} updated.')
                    return redirect('inspection_detail', pk=inspection.pk)
            except ValidationError as exc:
                form.add_error(None, exc)
    else:
        form = VehicleInspectionForm(instance=inspection)

    return render(request, 'core/inspection_form.html', {
        'form': form,
        'checklist': INSPECTION_CHECKLIST,
        'inspection': inspection,
        'existing_items': {item.name: item for item in inspection.items.all()},
        'existing_damages': inspection.damages.all(),
        'title': f'Edit {inspection.reference}',
        'photo_category_choices': InspectionPhoto.CATEGORY_CHOICES,
    })


@role_required(is_employee)
def inspection_detail(request, pk):
    inspection = get_object_or_404(
        VehicleInspection.objects.select_related(
            'booking__client', 'vehicle', 'inspector',
            'reviewed_by', 'approved_by',
        ).prefetch_related('items', 'damages', 'photos', 'audit_logs__user'),
        pk=pk,
    )
    context = {
        'inspection': inspection,
        'is_admin': is_admin(request.user),
        **_inspection_context(inspection),
    }
    return render(request, 'core/inspection_detail.html', context)


@role_required(is_employee)
def inspection_pdf(request, pk):
    inspection = get_object_or_404(
        VehicleInspection.objects.select_related(
            'booking__client',
            'vehicle',
            'inspector',
            'reviewed_by',
            'approved_by',
        ).prefetch_related('items', 'damages', 'photos'),
        pk=pk,
    )

    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=18 * mm,
        bottomMargin=16 * mm,
        title=f'Dragonkite Inspection {inspection.reference}',
        author='Dragon Kite Car Hire',
    )
    styles = getSampleStyleSheet()
    gold = colors.HexColor('#F5B335')
    charcoal = colors.HexColor('#16181D')
    muted = colors.HexColor('#5B616E')

    title_style = ParagraphStyle(
        'InspectionTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=20,
        textColor=charcoal,
        leading=24,
        spaceAfter=4,
    )
    section_style = ParagraphStyle(
        'Section',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=12,
        textColor=charcoal,
        leading=15,
        spaceBefore=10,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        'Body',
        parent=styles['BodyText'],
        fontName='Helvetica',
        fontSize=8.5,
        textColor=charcoal,
        leading=11,
    )

    story = []
    logo_path = os.path.join(settings.BASE_DIR, 'core', 'static', 'core', 'img', 'logo.jpeg')
    if os.path.exists(logo_path):
        try:
            logo = RLImage(logo_path, width=28 * mm, height=28 * mm)
            brand = Table([[logo, Paragraph(
                '<b>DRAGON KITE CAR HIRE</b><br/>Vehicle Inspection Report',
                ParagraphStyle(
                    'Brand',
                    parent=body_style,
                    fontSize=13,
                    leading=16,
                ),
            )]], colWidths=[34 * mm, 145 * mm])
            brand.setStyle(TableStyle([
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
                ('LINEBELOW', (0, 0), (-1, -1), 1.5, gold),
            ]))
            story.append(brand)
        except Exception:
            story.append(Paragraph('<b>DRAGON KITE CAR HIRE — Vehicle Inspection Report</b>', title_style))
    else:
        story.append(Paragraph('<b>DRAGON KITE CAR HIRE — Vehicle Inspection Report</b>', title_style))

    story.append(Paragraph(
        f'<b>{escape(inspection.reference)}</b> &nbsp; | &nbsp; '
        f'{escape(inspection.get_inspection_type_display())} &nbsp; | &nbsp; '
        f'<font color="#5B616E">{escape(inspection.get_status_display())}</font>',
        title_style,
    ))

    def paragraph(value):
        return Paragraph(escape(str(value if value not in (None, '') else '—')), body_style)

    overview = [
        ['Vehicle', 'Booking / Customer', 'Inspector'],
        [
            paragraph(
                f'{inspection.vehicle.registration_number}\n'
                f'{inspection.vehicle.make} {inspection.vehicle.model_name}'
            ),
            paragraph(
                f'Booking #{inspection.booking.pk}\n'
                f'{inspection.booking.client.full_name}'
            ),
            paragraph(
                inspection.inspector.get_full_name() or inspection.inspector.username
            ),
        ],
        ['Inspection date', 'Odometer / Fuel', 'Approval status'],
        [
            paragraph(timezone.localtime(inspection.inspection_date).strftime('%d %b %Y, %H:%M')),
            paragraph(
                f'{inspection.odometer_reading if inspection.odometer_reading is not None else "—"} km\n'
                f'{inspection.get_fuel_level_display() or "—"}'
            ),
            paragraph(inspection.get_status_display()),
        ],
    ]
    overview_table = Table(overview, colWidths=[59 * mm, 59 * mm, 59 * mm], repeatRows=1)
    overview_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), charcoal),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('BACKGROUND', (0, 2), (-1, 2), charcoal),
        ('TEXTCOLOR', (0, 2), (-1, 2), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTNAME', (0, 2), (-1, 2), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 8),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#D5D8DE')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(overview_table)

    story.append(Paragraph('Condition assessment', section_style))
    checklist_data = [['Category', 'Item', 'Condition', 'Notes']]
    for item in inspection.items.all():
        checklist_data.append([
            item.get_category_display(),
            item.name,
            item.get_condition_display(),
            item.notes or '—',
        ])
    if len(checklist_data) == 1:
        checklist_data.append(['—', 'No checklist records', '—', '—'])
    checklist_table = Table(
        checklist_data,
        colWidths=[35 * mm, 55 * mm, 32 * mm, 55 * mm],
        repeatRows=1,
    )
    checklist_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), charcoal),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 7.5),
        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#D5D8DE')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 4),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F7F7F8')]),
    ]))
    story.append(checklist_table)

    context = _inspection_context(inspection)
    if context['previous']:
        story.append(Paragraph('Pre-hire / post-hire comparison', section_style))
        comparison_data = [['Item', 'Pre-hire', 'Post-hire']]
        for row in context['comparison']:
            comparison_data.append([
                row['name'],
                row['previous'].get_condition_display() if row['previous'] else '—',
                row['current'].get_condition_display() if row['current'] else '—',
            ])
        comparison_table = Table(comparison_data, colWidths=[92 * mm, 43 * mm, 43 * mm], repeatRows=1)
        comparison_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), charcoal),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 7.5),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#D5D8DE')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F7F7F8')]),
        ]))
        story.append(comparison_table)
        story.append(Spacer(1, 3 * mm))
        story.append(paragraph(
            f'Pre-hire odometer: {context["previous"].odometer_reading or "—"} km; '
            f'Post-hire odometer: {inspection.odometer_reading or "—"} km | '
            f'Pre-hire fuel: {context["previous"].get_fuel_level_display() or "—"}; '
            f'Post-hire fuel: {inspection.get_fuel_level_display() or "—"}'
        ))

    story.append(Paragraph('Damage and defect reports', section_style))
    damage_data = [['Location', 'Description', 'Severity', 'Status']]
    for row in context['damage_comparison']:
        damage = row['damage']
        if row['existing']:
            status = 'Existing / previously reported'
        elif damage.newly_identified:
            status = 'Newly identified'
        elif damage.existed_before_rental:
            status = 'Existing before rental'
        else:
            status = 'Reported'
        damage_data.append([
            damage.location,
            damage.description,
            damage.get_severity_display(),
            status,
        ])
    if len(damage_data) == 1:
        damage_data.append(['—', 'No damage or defect records reported', '—', '—'])
    damage_table = Table(damage_data, colWidths=[42 * mm, 73 * mm, 27 * mm, 36 * mm], repeatRows=1)
    damage_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), charcoal),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, -1), 7.5),
        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#D5D8DE')),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F7F7F8')]),
    ]))
    story.append(damage_table)
    story.append(Spacer(1, 3 * mm))
    story.append(paragraph(
        'Damage findings are for management review only. '
        'They do not automatically create customer charges or determine fault.'
    ))

    story.append(Paragraph('Remarks', section_style))
    remarks_data = [
        ['Inspection notes', 'Visual roadworthiness observations'],
        [
            paragraph(inspection.notes or '—'),
            paragraph(
                f'{inspection.roadworthiness_notes or "—"}\n'
                'Visual observations only — not a certified mechanical examination.'
            ),
        ],
    ]
    remarks_table = Table(remarks_data, colWidths=[89 * mm, 89 * mm])
    remarks_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), charcoal),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#D5D8DE')),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
    ]))
    story.append(remarks_table)

    photos = list(inspection.photos.all())
    if photos:
        story.append(Paragraph('Photographs', section_style))
        photo_cells = []
        row = []
        for photo in photos[:8]:
            try:
                photo.image.open('rb')
                pil_image = PILImage.open(photo.image)
                pil_image.seek(0)
                pil_image = pil_image.convert('RGB')
                pil_image.thumbnail((900, 900))
                image_buffer = BytesIO()
                pil_image.save(image_buffer, format='JPEG', quality=78)
                image_buffer.seek(0)
                pdf_image = RLImage(image_buffer, width=82 * mm, height=55 * mm)
                caption = Paragraph(
                    f'<b>{escape(photo.get_category_display())}</b><br/>'
                    f'{escape(photo.description or "")}',
                    body_style,
                )
                row.append([pdf_image, caption])
                if len(row) == 2:
                    photo_cells.append(row)
                    row = []
            except Exception:
                continue
            finally:
                try:
                    photo.image.close()
                except Exception:
                    pass
        if row:
            photo_cells.append(row)
        if photo_cells:
            for photo_row in photo_cells:
                cell_row = []
                for content in photo_row:
                    cell_row.append(content)
                while len(cell_row) < 2:
                    cell_row.append('')
                photo_table = Table([cell_row], colWidths=[89 * mm, 89 * mm])
                photo_table.setStyle(TableStyle([
                    ('VALIGN', (0, 0), (-1, -1), 'TOP'),
                    ('BOX', (0, 0), (-1, -1), 0.35, colors.HexColor('#D5D8DE')),
                    ('INNERGRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#D5D8DE')),
                    ('LEFTPADDING', (0, 0), (-1, -1), 4),
                    ('RIGHTPADDING', (0, 0), (-1, -1), 4),
                    ('TOPPADDING', (0, 0), (-1, -1), 4),
                    ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
                ]))
                story.append(photo_table)
                story.append(Spacer(1, 3 * mm))

    def add_page_number(canvas, document):
        canvas.saveState()
        canvas.setStrokeColor(gold)
        canvas.setLineWidth(1)
        canvas.line(16 * mm, 12 * mm, 194 * mm, 12 * mm)
        canvas.setFont('Helvetica', 8)
        canvas.setFillColor(muted)
        canvas.drawString(16 * mm, 7 * mm, f'Dragon Kite Car Hire • {inspection.reference}')
        canvas.drawRightString(194 * mm, 7 * mm, f'Page {document.page}')
        canvas.restoreState()

    doc.build(story, onFirstPage=add_page_number, onLaterPages=add_page_number)
    pdf = buffer.getvalue()
    buffer.close()

    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = (
        f'attachment; filename="{inspection.reference}.pdf"'
    )
    response['X-Content-Type-Options'] = 'nosniff'
    return response


@role_required(is_employee)
def delete_inspection_photo(request, inspection_pk, photo_pk):
    inspection = get_object_or_404(VehicleInspection, pk=inspection_pk)
    if inspection.is_locked:
        messages.error(request, 'Approved inspection records and photographs cannot be altered.')
        return redirect('inspection_detail', pk=inspection.pk)
    if request.method == 'POST':
        photo = get_object_or_404(InspectionPhoto, pk=photo_pk, inspection=inspection)
        photo.image.delete(save=False)
        photo.delete()
        _log_inspection(
            inspection,
            request.user,
            'photo_deleted',
            f'Deleted an inspection photograph before approval.',
        )
        messages.success(request, 'Photograph deleted.')
    return redirect('inspection_detail', pk=inspection.pk)


@role_required(is_admin)
def review_inspection(request, pk):
    inspection = get_object_or_404(VehicleInspection, pk=pk)
    if request.method == 'POST' and not inspection.is_locked:
        inspection.status = 'requires_review'
        inspection.reviewed_by = request.user
        inspection.reviewed_at = timezone.now()
        inspection.save(update_fields=[
            'status', 'reviewed_by', 'reviewed_at', 'updated_at',
        ])
        _log_inspection(
            inspection,
            request.user,
            'reviewed',
            'Marked for management review.',
        )
        notify_staff(
            'inspection',
            'Inspection requires review',
            f'{inspection.reference} requires management review.',
            f'inspection-review:{inspection.pk}:{inspection.reviewed_at.isoformat()}',
            reverse('inspection_detail', args=[inspection.pk]),
        )
        messages.success(request, f'{inspection.reference} marked for review.')
    return redirect('inspection_detail', pk=inspection.pk)


@role_required(is_admin)
def approve_inspection(request, pk):
    inspection = get_object_or_404(VehicleInspection, pk=pk)
    if request.method == 'POST' and inspection.status in ('completed', 'requires_review'):
        inspection.status = 'approved'
        inspection.approved_by = request.user
        inspection.approved_at = timezone.now()
        inspection.save(update_fields=[
            'status', 'approved_by', 'approved_at', 'updated_at',
        ])
        _log_inspection(
            inspection,
            request.user,
            'approved',
            'Approved by an administrator.',
        )
        notify_staff(
            'inspection',
            'Inspection approved',
            f'{inspection.reference} was approved.',
            f'inspection-approved:{inspection.pk}:{inspection.approved_at.isoformat()}',
            reverse('inspection_detail', args=[inspection.pk]),
        )
        messages.success(request, f'{inspection.reference} approved.')
    return redirect('inspection_detail', pk=inspection.pk)


class ChangePasswordView(SuccessMessageMixin, auth_views.PasswordChangeView):
    template_name = 'core/form_page.html'
    success_url = reverse_lazy('after_login')
    success_message = 'Your password has been changed.'
    extra_context = {
        'title': 'Change my password',
        'button': 'Save new password',
        'back_url': reverse_lazy('after_login'),
    }

@role_required(is_employee)
def extend_booking(request, pk):
    from .forms import BookingExtensionForm

    booking = get_object_or_404(
        Booking.objects.select_related('client', 'vehicle'),
        pk=pk,
        status__in=['reserved', 'active'],
    )
    old_return = booking.expected_return

    if request.method == 'POST':
        form = BookingExtensionForm(request.POST, instance=booking)
        if form.is_valid():
            form.save()
            messages.success(
                request,
                f'{booking.client} extended {booking.vehicle}. Return moved from '
                f'{timezone.localtime(old_return):%d %b, %I:%M %p} to '
                f'{timezone.localtime(booking.expected_return):%d %b, %I:%M %p}. '
                f'Rental is now KSh {booking.amount:,.0f}.',
            )
            return redirect('booking_list')
    else:
        form = BookingExtensionForm(instance=booking)

    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Extend booking: {booking.client} · {booking.vehicle}',
        'button': 'Save new return date',
        'back_url': reverse('booking_list'),
    })


InsuranceForm = modelform_factory(
    VehicleInsurance,
    fields=['vehicle', 'company', 'policy_number', 'expiry_date'],
    widgets={'expiry_date': DateInput(format='%Y-%m-%d', attrs={'type': 'date'})},
)


@role_required(is_employee)
def insurance_list(request):
    policies = VehicleInsurance.objects.select_related('vehicle').order_by('expiry_date')
    insured_ids = [p.vehicle_id for p in policies]
    uninsured = Vehicle.objects.exclude(id__in=insured_ids).order_by('registration_number')
    return render(request, 'core/insurance_list.html', {
        'policies': policies,
        'uninsured': uninsured,
    })


@role_required(is_employee)
def add_insurance(request):
    if request.method == 'POST':
        form = InsuranceForm(request.POST)
        if form.is_valid():
            policy = form.save()
            messages.success(request, f'Insurance saved for {policy.vehicle}.')
            return redirect('insurance_list')
    else:
        form = InsuranceForm(initial={'vehicle': request.GET.get('vehicle')})
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': 'Add vehicle insurance',
        'button': 'Save insurance',
        'back_url': reverse('insurance_list'),
    })


@role_required(is_employee)
def edit_insurance(request, pk):
    policy = get_object_or_404(VehicleInsurance, pk=pk)
    if request.method == 'POST':
        form = InsuranceForm(request.POST, instance=policy)
        if form.is_valid():
            form.save()
            messages.success(request, f'Insurance updated for {policy.vehicle}.')
            return redirect('insurance_list')
    else:
        form = InsuranceForm(instance=policy)
    return render(request, 'core/form_page.html', {
        'form': form,
        'title': f'Edit insurance: {policy.vehicle}',
        'button': 'Save changes',
        'back_url': reverse('insurance_list'),
    })