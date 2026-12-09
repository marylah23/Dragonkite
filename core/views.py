import csv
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
from django.forms import modelform_factory
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone

from .forms import (
    BookingForm, ClientForm, ExpenseForm, PaymentForm, ReturnForm, RoleForm,
    StaffForm, VehicleForm, VoidPaymentForm,
)
from .models import Booking, Client, Expense, Owner, OwnerAgreement, Payment, Vehicle
from .services import booking_conflicts, busy_vehicle_ids, vehicle_available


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


@login_required
def after_login(request):
    if is_admin(request.user):
        return redirect('admin_dashboard')
    return redirect('employee_dashboard')


@role_required(is_employee)
def employee_dashboard(request):
    now = timezone.now()
    today = timezone.localdate()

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
    }
    return render(request, 'core/employee_dashboard.html', context)


@role_required(is_admin)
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

    # Money still owed: every booking that has started, minus what's been paid
    owing = []
    outstanding = 0
    started = (
        Booking.objects.filter(status__in=['active', 'returned'])
        .select_related('client', 'vehicle')
        .prefetch_related('payments')
    )
    for b in started:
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
        'overdue': Booking.objects.filter(
            status='active', expected_return__lt=now
        ).select_related('client', 'vehicle'),
        'late_returns': Booking.objects.filter(
            status='returned', actual_return__gt=F('expected_return')
        ).select_related('client', 'vehicle').order_by('-actual_return')[:5],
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

    bookings = Booking.objects.select_related('client', 'vehicle').prefetch_related('payments')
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
    OwnerForm = modelform_factory(Owner, fields=['full_name', 'phone'])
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


def role_of(user):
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
            entry = owners.setdefault(vehicle.owner_id, {'owner': vehicle.owner, 'due': 0, 'vehicles': 0})
            entry['due'] += owner_due
            entry['vehicles'] += 1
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

    # Money actually received in this month, by payment method
    by_method = {}
    for p in Payment.objects.filter(paid_on__year=year, paid_on__month=month, voided=False):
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
    writer.writerow(['Vehicle', 'Owner', 'Bookings', 'Revenue', 'Owner payment', 'Expenses', 'Profit'])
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
    writer.writerow(['Net profit', data['net_profit']])
    writer.writerow([])
    writer.writerow(['Owner payouts'])
    writer.writerow(['Owner', 'Vehicles', 'Amount due'])
    for o in data['owner_rows']:
        writer.writerow([o['owner'].full_name, o['vehicles'], o['due']])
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
    OwnerForm = modelform_factory(Owner, fields=['full_name', 'phone'])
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


class ChangePasswordView(SuccessMessageMixin, auth_views.PasswordChangeView):
    template_name = 'core/form_page.html'
    success_url = reverse_lazy('after_login')
    success_message = 'Your password has been changed.'
    extra_context = {
        'title': 'Change my password',
        'button': 'Save new password',
        'back_url': reverse_lazy('after_login'),
    }