from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import TestCase, Client as TestClient
from django.urls import reverse
from django.utils import timezone

from .forms import BookingForm, PaymentForm
from .models import Booking, Client, Expense, Owner, OwnerAgreement, Payment, Vehicle
from .services import busy_vehicle_ids, vehicle_available
from .views import build_report


class DragonkiteTestCase(TestCase):
    def setUp(self):
        self.test_client = TestClient()
        self.owner = Owner.objects.create(full_name='Test Owner', phone='0700000000')
        self.vehicle = Vehicle.objects.create(
            registration_number='KAA 123A',
            make='Toyota',
            model_name='Corolla',
            owner=self.owner,
        )
        self.client = Client.objects.create(
            full_name='Test Client',
            phone='0711111111',
            email='client@example.com',
            id_number='ID123',
            driving_licence_number='DL123',
        )
        self.now = timezone.now()

        employee_group = Group.objects.create(name='Employee')
        admin_group = Group.objects.create(name='Administrator')
        self.employee = get_user_model().objects.create_user(
            username='employee',
            password='Strong-Password-123',
        )
        self.employee.groups.add(employee_group)
        self.admin = get_user_model().objects.create_superuser(
            username='admin',
            password='Strong-Password-123',
            email='admin@example.com',
        )
        self.admin.groups.add(admin_group)

    def booking(self, **overrides):
        values = {
            'client': self.client,
            'vehicle': self.vehicle,
            'collection_date': self.now + timedelta(days=1),
            'expected_return': self.now + timedelta(days=3),
            'daily_rate': Decimal('5000'),
            'status': 'reserved',
        }
        values.update(overrides)
        return Booking.objects.create(**values)


class AvailabilityTests(DragonkiteTestCase):
    def test_future_reservation_blocks_vehicle_during_its_period(self):
        self.booking()

        self.assertFalse(vehicle_available(
            self.vehicle.pk,
            self.now + timedelta(days=1, hours=2),
            self.now + timedelta(days=2),
        ))

    def test_future_reservation_is_not_busy_before_collection(self):
        future = self.booking()

        busy = set(busy_vehicle_ids(self.now))

        self.assertNotIn(future.vehicle_id, busy)

    def test_cancelled_reservation_does_not_block_vehicle(self):
        booking = self.booking(status='cancelled')

        self.assertTrue(vehicle_available(
            self.vehicle.pk,
            booking.collection_date,
            booking.expected_return,
        ))

    def test_active_booking_blocks_conflicting_reservation(self):
        active = self.booking(status='active')

        self.assertFalse(vehicle_available(
            self.vehicle.pk,
            active.collection_date - timedelta(hours=1),
            active.expected_return - timedelta(hours=1),
        ))

    def test_adjacent_booking_is_allowed(self):
        first = self.booking()

        self.assertTrue(vehicle_available(
            self.vehicle.pk,
            first.expected_return,
            first.expected_return + timedelta(days=1),
        ))


class BookingIntegrityTests(DragonkiteTestCase):
    def test_booking_clean_rejects_invalid_date_range(self):
        booking = Booking(
            client=self.client,
            vehicle=self.vehicle,
            collection_date=self.now + timedelta(days=3),
            expected_return=self.now + timedelta(days=2),
            daily_rate=Decimal('5000'),
            status='reserved',
        )
        with self.assertRaises(ValidationError):
            booking.clean()

    def test_booking_clean_rejects_overlap(self):
        existing = self.booking()
        proposed = Booking(
            client=self.client,
            vehicle=self.vehicle,
            collection_date=existing.collection_date + timedelta(hours=1),
            expected_return=existing.expected_return - timedelta(hours=1),
            daily_rate=Decimal('5000'),
            status='reserved',
        )

        with self.assertRaises(ValidationError):
            proposed.clean()

    def test_edit_booking_cannot_introduce_overlap(self):
        first = self.booking()
        second = self.booking(
            collection_date=self.now + timedelta(days=4),
            expected_return=self.now + timedelta(days=5),
        )
        self.test_client.force_login(self.admin)
        response = self.test_client.post(reverse('edit_booking', args=[second.pk]), {
            'client': self.client.pk,
            'vehicle': self.vehicle.pk,
            'collection_date': first.collection_date.strftime('%Y-%m-%d %H:%M'),
            'expected_return': first.expected_return.strftime('%Y-%m-%d %H:%M'),
            'daily_rate': '5000',
            'destination': 'Nairobi',
            'purpose': 'Business',
        })

        second.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(second.collection_date, self.now + timedelta(days=4))

    def test_new_booking_rechecks_conflict_inside_view(self):
        self.booking()
        self.client_login()

        response = self.test_client.post(reverse('new_booking'), {
            'client': self.client.pk,
            'vehicle': self.vehicle.pk,
            'collection_date': (self.now + timedelta(days=1, hours=1)).strftime('%Y-%m-%d %H:%M'),
            'expected_return': (self.now + timedelta(days=2)).strftime('%Y-%m-%d %H:%M'),
            'daily_rate': '5000',
            'destination': 'Mombasa',
            'purpose': 'Holiday',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Booking.objects.count(), 1)

    def test_reservation_pickup_and_return_lifecycle(self):
        booking = self.booking()
        self.client_login()

        pickup = self.test_client.post(reverse('pick_up_booking', args=[booking.pk]))
        self.assertEqual(pickup.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'active')

        actual_return = booking.expected_return + timedelta(hours=2)
        returned = self.test_client.post(reverse('record_return'), {
            'booking': booking.pk,
            'actual_return': timezone.localtime(actual_return).strftime('%Y-%m-%d %H:%M'),
            'late_fee': '100',
            'condition_notes': 'No damage',
        })
        self.assertEqual(returned.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'returned')
        self.assertTrue(
            booking.returned_late,
            f'actual={booking.actual_return!r}, expected={booking.expected_return!r}',
        )

    def test_reservation_cancellation_removes_availability_block(self):
        booking = self.booking()
        self.client_login()

        response = self.test_client.post(reverse('cancel_booking', args=[booking.pk]))

        self.assertEqual(response.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'cancelled')
        self.assertTrue(vehicle_available(
            self.vehicle.pk,
            booking.collection_date,
            booking.expected_return,
        ))

    def client_login(self):
        self.test_client.login(username='employee', password='Strong-Password-123')


class PaymentIntegrityTests(DragonkiteTestCase):
    def test_reservation_deposit_is_accepted(self):
        booking = self.booking(
            collection_date=self.now + timedelta(days=2),
            expected_return=self.now + timedelta(days=4),
        )
        self.client_login()

        response = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': '1000',
            'method': 'mpesa',
            'reference': 'DEP001',
        })

        self.assertEqual(response.status_code, 302)
        payment = Payment.objects.get(booking=booking)
        self.assertEqual(payment.amount, Decimal('1000'))

    def test_payment_cannot_exceed_balance(self):
        booking = self.booking(status='active')
        self.client_login()

        response = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': str(booking.balance + Decimal('1')),
            'method': 'cash',
            'reference': '',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(Payment.objects.filter(booking=booking).exists())

    def test_stale_payment_recheck_rejects_second_overpayment(self):
        booking = self.booking(status='active')
        first_balance = booking.balance
        self.client_login()

        first = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': str(first_balance),
            'method': 'bank',
            'reference': '',
        })
        self.assertEqual(first.status_code, 302)

        second = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': '1',
            'method': 'cash',
            'reference': '',
        })
        self.assertEqual(second.status_code, 200)
        self.assertEqual(Payment.objects.filter(booking=booking, voided=False).count(), 1)

    def test_void_preserves_audit_and_updates_balance(self):
        booking = self.booking(status='active')
        payment = Payment.objects.create(
            booking=booking,
            amount=Decimal('1000'),
            method='mpesa',
            recorded_by=self.employee,
        )
        balance_before = booking.balance
        self.test_client.force_login(self.admin)

        response = self.test_client.post(reverse('void_payment', args=[payment.pk]), {
            'reason': 'Duplicate entry',
        })

        self.assertEqual(response.status_code, 302)
        payment.refresh_from_db()
        booking.refresh_from_db()
        self.assertTrue(payment.voided)
        self.assertEqual(payment.void_reason, 'Duplicate entry')
        self.assertEqual(payment.voided_by, self.admin)
        self.assertEqual(booking.balance, balance_before + Decimal('1000'))

    def test_payment_amount_must_be_positive(self):
        form = PaymentForm(data={
            'booking': self.booking(status='active').pk,
            'amount': '0',
            'method': 'cash',
            'reference': '',
        })
        self.assertFalse(form.is_valid())

    def client_login(self):
        self.test_client.login(username='employee', password='Strong-Password-123')


class FinancialReportTests(DragonkiteTestCase):
    def test_monthly_report_and_owner_profit_calculations(self):
        agreement = OwnerAgreement.objects.create(
            vehicle=self.vehicle,
            basis='percentage',
            rate=Decimal('30'),
        )
        booking = self.booking(
            collection_date=self.now.replace(day=1, hour=10, minute=0, second=0, microsecond=0),
            expected_return=self.now.replace(day=3, hour=10, minute=0, second=0, microsecond=0),
            status='returned',
            daily_rate=Decimal('5000'),
        )
        Expense.objects.create(
            vehicle=self.vehicle,
            category='service',
            amount=Decimal('1000'),
            date=timezone.localdate(),
            recorded_by=self.admin,
        )

        data = build_report(timezone.localdate().replace(day=1))

        self.assertEqual(data['revenue'], Decimal('10000'))
        self.assertEqual(data['owners_due'], Decimal('3000'))
        self.assertEqual(data['expenses_total'], Decimal('1000'))
        self.assertEqual(data['net_profit'], Decimal('6300'))
