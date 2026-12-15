from datetime import datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.template.loader import render_to_string
from django.test import (
    SimpleTestCase, TestCase, Client as TestClient, override_settings,
)
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from io import BytesIO
from PIL import Image

from .forms import (
    BookingForm, InspectionPhotoForm, PaymentForm, INSPECTION_CHECKLIST,
)
from .models import (
    Booking, Client, Expense, InspectionDamage, InspectionItem, InspectionPhoto,
    Notification, Owner, OwnerAgreement, Payment, Vehicle, VehicleInspection,
)
from .services import busy_vehicle_ids, sync_operational_notifications, vehicle_available
from .services import notify_staff
from .views import build_report


class StaticAssetUrlTests(SimpleTestCase):
    def test_dashboard_assets_use_site_root(self):
        for template_name in (
            'core/employee_dashboard.html',
            'core/admin_dashboard.html',
        ):
            with self.subTest(template_name=template_name):
                rendered = render_to_string(
                    template_name,
                    {'user': AnonymousUser()},
                )

                self.assertIn('href="/static/core/css/dashboard.css"', rendered)
                self.assertIn('src="/static/core/img/logo.jpeg"', rendered)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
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

        employee_group, _ = Group.objects.get_or_create(name='Employee')
        admin_group, _ = Group.objects.get_or_create(name='Administrator')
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

    def test_edit_booking_cannot_reduce_charge_below_recorded_payments(self):
        booking = self.booking(status='active')
        Payment.objects.create(
            booking=booking,
            amount=Decimal('5000'),
            method='mpesa',
            recorded_by=self.employee,
        )
        self.test_client.force_login(self.admin)

        response = self.test_client.post(reverse('edit_booking', args=[booking.pk]), {
            'client': self.client.pk,
            'vehicle': self.vehicle.pk,
            'collection_date': booking.collection_date.strftime('%Y-%m-%d %H:%M'),
            'expected_return': booking.expected_return.strftime('%Y-%m-%d %H:%M'),
            'daily_rate': '1000',
            'destination': 'Nairobi',
            'purpose': 'Business',
        })

        booking.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(booking.daily_rate, Decimal('5000'))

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

    def test_full_and_partial_payment_recording_updates_reconciliation(self):
        booking = self.booking(status='active', car_wash_fee=Decimal('0'))
        self.client_login()

        first = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': '3000',
            'method': 'mpesa',
            'reference': 'PART-1',
        })
        second = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': '2000',
            'method': 'bank',
            'reference': 'PART-2',
        })
        full = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': '5000',
            'method': 'cash',
            'reference': 'FULL',
        })

        booking.refresh_from_db()
        payments = Payment.objects.filter(booking=booking, voided=False)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(full.status_code, 302)
        self.assertEqual(payments.count(), 3)
        self.assertEqual(
            sum((payment.amount for payment in payments), Decimal('0')),
            Decimal('10000'),
        )
        self.assertEqual(booking.amount_paid, Decimal('10000'))
        self.assertEqual(booking.balance, Decimal('0'))

    def test_voided_payment_is_excluded_after_partial_payments(self):
        booking = self.booking(status='active')
        first = Payment.objects.create(
            booking=booking,
            amount=Decimal('3000'),
            method='mpesa',
            recorded_by=self.employee,
        )
        voided = Payment.objects.create(
            booking=booking,
            amount=Decimal('2000'),
            method='bank',
            recorded_by=self.employee,
        )
        self.test_client.force_login(self.admin)

        response = self.test_client.post(
            reverse('void_payment', args=[voided.pk]),
            {'reason': 'Wrong booking'},
        )

        booking.refresh_from_db()
        first.refresh_from_db()
        voided.refresh_from_db()
        report = build_report(timezone.localdate().replace(day=1))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(voided.voided)
        self.assertFalse(first.voided)
        self.assertEqual(booking.amount_paid, Decimal('3000'))
        self.assertEqual(booking.balance, Decimal('7300'))
        self.assertEqual(report['collected'], Decimal('3000'))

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

    def test_dashboard_report_and_csv_reconcile_with_multiple_records(self):
        agreement = OwnerAgreement.objects.create(
            vehicle=self.vehicle,
            basis='percentage',
            rate=Decimal('30'),
        )
        booking = self.booking(
            collection_date=self.now.replace(
                day=1,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            expected_return=self.now.replace(
                day=3,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            status='returned',
            daily_rate=Decimal('5000'),
            late_fee=Decimal('100'),
            car_wash_fee=Decimal('300'),
        )
        Payment.objects.create(
            booking=booking,
            amount=Decimal('4000'),
            paid_on=self.now,
            method='mpesa',
        )
        Payment.objects.create(
            booking=booking,
            amount=Decimal('2000'),
            paid_on=self.now,
            method='bank',
        )
        Payment.objects.create(
            booking=booking,
            amount=Decimal('500'),
            paid_on=self.now,
            method='cash',
            voided=True,
            void_reason='Duplicate entry',
        )
        Expense.objects.create(
            vehicle=self.vehicle,
            category='service',
            amount=Decimal('700'),
            date=timezone.localdate(),
            recorded_by=self.admin,
        )
        Expense.objects.create(
            vehicle=self.vehicle,
            category='repair',
            amount=Decimal('300'),
            date=timezone.localdate(),
            recorded_by=self.admin,
        )

        report = build_report(timezone.localdate().replace(day=1))
        self.test_client.force_login(self.admin)
        dashboard_response = self.test_client.get(reverse('admin_dashboard'))
        csv_response = self.test_client.get(
            reverse('report_csv'),
            {'month': timezone.localdate().strftime('%Y-%m')},
        )

        self.assertEqual(report['revenue'], Decimal('10000'))
        self.assertEqual(report['late_fees_total'], Decimal('100'))
        self.assertEqual(report['car_wash_total'], Decimal('300'))
        self.assertEqual(report['expenses_total'], Decimal('1000'))
        self.assertEqual(report['owners_due'], Decimal('3000'))
        self.assertEqual(report['net_profit'], Decimal('6400'))
        self.assertEqual(report['collected'], Decimal('6000'))
        self.assertEqual(
            agreement.amount_due(report['revenue'], booking.days),
            Decimal('3000'),
        )
        self.assertContains(dashboard_response, 'Rental revenue (KSh)')
        self.assertContains(dashboard_response, '>10,000<', html=False)
        self.assertContains(dashboard_response, '>4,400<', html=False)
        self.assertContains(dashboard_response, '>3,000<', html=False)
        self.assertContains(dashboard_response, '>6,400<', html=False)
        csv_content = csv_response.content.decode()
        self.assertIn('Expenses,1000', csv_content)
        self.assertIn('Money collected,6000', csv_content)
        self.assertIn('Late charges,100', csv_content)
        self.assertIn('M-Pesa,4000', csv_content)
        self.assertIn('Bank transfer,2000', csv_content)

    def test_cross_month_booking_remains_in_start_month(self):
        booking = self.booking(
            collection_date=timezone.make_aware(datetime(2026, 12, 31, 12)),
            expected_return=timezone.make_aware(datetime(2027, 1, 2, 12)),
            status='returned',
            actual_return=timezone.make_aware(datetime(2027, 1, 2, 12)),
            daily_rate=Decimal('5000'),
            car_wash_fee=Decimal('0'),
        )

        december = build_report(datetime(2026, 12, 1).date())
        january = build_report(datetime(2027, 1, 1).date())

        self.assertEqual(december['revenue'], Decimal('10000'))
        self.assertEqual(january['revenue'], Decimal('0'))
        self.assertEqual(booking.amount, Decimal('10000'))

    def test_early_return_and_cancelled_booking_use_existing_rules(self):
        returned = self.booking(
            collection_date=self.now.replace(
                day=1,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            expected_return=self.now.replace(
                day=3,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            actual_return=self.now.replace(
                day=2,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            status='returned',
            daily_rate=Decimal('5000'),
            car_wash_fee=Decimal('0'),
        )
        cancelled = self.booking(
            collection_date=self.now.replace(
                day=4,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            expected_return=self.now.replace(
                day=6,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            status='cancelled',
            daily_rate=Decimal('7000'),
        )

        data = build_report(timezone.localdate().replace(day=1))

        self.assertEqual(returned.days, 1)
        self.assertEqual(returned.amount, Decimal('5000'))
        self.assertEqual(cancelled.status, 'cancelled')
        self.assertEqual(data['revenue'], Decimal('5000'))

    def test_expenses_are_recorded_and_appear_in_their_period(self):
        self.test_client.force_login(self.admin)
        first = self.test_client.post(reverse('record_expense'), {
            'vehicle': self.vehicle.pk,
            'category': 'service',
            'amount': '700',
            'date': '2026-12-10',
            'description': 'Service',
        })
        second = self.test_client.post(reverse('record_expense'), {
            'vehicle': self.vehicle.pk,
            'category': 'repair',
            'amount': '300',
            'date': '2026-12-20',
            'description': 'Repair',
        })

        december = build_report(datetime(2026, 12, 1).date())
        january = build_report(datetime(2027, 1, 1).date())
        expenses = Expense.objects.filter(
            vehicle=self.vehicle,
            date__year=2026,
            date__month=12,
        )

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.assertEqual(expenses.count(), 2)
        self.assertEqual(
            sum((expense.amount for expense in expenses), Decimal('0')),
            Decimal('1000'),
        )
        self.assertEqual(december['expenses_total'], Decimal('1000'))
        self.assertEqual(january['expenses_total'], Decimal('0'))

    def test_existing_owner_agreement_types_calculate_as_configured(self):
        per_day_vehicle = self.vehicle
        monthly_owner = Owner.objects.create(
            full_name='Monthly Owner',
            phone='0700000001',
        )
        monthly_vehicle = Vehicle.objects.create(
            registration_number='KBB 222B',
            make='Nissan',
            model_name='X-Trail',
            owner=monthly_owner,
        )
        percentage_owner = Owner.objects.create(
            full_name='Percentage Owner',
            phone='0700000002',
        )
        percentage_vehicle = Vehicle.objects.create(
            registration_number='KCC 333C',
            make='Honda',
            model_name='CR-V',
            owner=percentage_owner,
        )
        OwnerAgreement.objects.create(
            vehicle=per_day_vehicle,
            basis='per_day',
            rate=Decimal('1000'),
        )
        OwnerAgreement.objects.create(
            vehicle=monthly_vehicle,
            basis='monthly',
            rate=Decimal('5000'),
        )
        OwnerAgreement.objects.create(
            vehicle=percentage_vehicle,
            basis='percentage',
            rate=Decimal('20'),
        )
        per_day_booking = self.booking(
            collection_date=self.now.replace(
                day=1,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            expected_return=self.now.replace(
                day=3,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            status='returned',
            daily_rate=Decimal('5000'),
            car_wash_fee=Decimal('0'),
        )
        monthly_booking = self.booking(
            vehicle=monthly_vehicle,
            collection_date=self.now.replace(
                day=4,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            expected_return=self.now.replace(
                day=6,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            status='returned',
            daily_rate=Decimal('5000'),
            car_wash_fee=Decimal('0'),
        )
        percentage_booking = self.booking(
            vehicle=percentage_vehicle,
            collection_date=self.now.replace(
                day=7,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            expected_return=self.now.replace(
                day=9,
                hour=10,
                minute=0,
                second=0,
                microsecond=0,
            ),
            status='returned',
            daily_rate=Decimal('5000'),
            car_wash_fee=Decimal('0'),
        )

        data = build_report(timezone.localdate().replace(day=1))

        self.assertEqual(per_day_booking.days, 2)
        self.assertEqual(monthly_booking.days, 2)
        self.assertEqual(percentage_booking.days, 2)
        self.assertEqual(data['revenue'], Decimal('30000'))
        self.assertEqual(data['owners_due'], Decimal('9000'))
        self.assertEqual(
            [row['owner_due'] for row in data['vehicle_rows'] if row['owner_due'] is not None],
            [Decimal('2000'), Decimal('5000'), Decimal('2000')],
        )


class VehicleInspectionTests(DragonkiteTestCase):
    def inspection(self, inspection_type='pre_hire', **overrides):
        values = {
            'booking': self.booking(status='active'),
            'vehicle': self.vehicle,
            'inspection_type': inspection_type,
            'inspector': self.employee,
            'status': 'completed',
        }
        values.update(overrides)
        return VehicleInspection.objects.create(**values)

    def test_pre_and_post_inspections_are_linked_to_one_booking(self):
        pre = self.inspection()
        post = VehicleInspection.objects.create(
            booking=pre.booking,
            vehicle=self.vehicle,
            inspection_type='post_hire',
            inspector=self.employee,
            status='completed',
        )

        self.assertEqual(pre.booking_id, post.booking_id)
        self.assertEqual(pre.vehicle_id, post.vehicle_id)
        self.assertEqual(pre.booking.inspections.count(), 2)

    def test_booking_vehicle_mismatch_is_rejected(self):
        other_owner = Owner.objects.create(full_name='Other', phone='0700000001')
        other_vehicle = Vehicle.objects.create(
            registration_number='KZZ 999Z',
            make='Mazda',
            model_name='CX-5',
            owner=other_owner,
        )
        booking = self.booking(status='active')
        inspection = VehicleInspection(
            booking=booking,
            vehicle=other_vehicle,
            inspection_type='pre_hire',
            inspector=self.employee,
        )

        with self.assertRaises(ValidationError):
            inspection.clean()

    def test_checklist_and_multiple_damage_records_belong_to_inspection(self):
        inspection = self.inspection()
        InspectionItem.objects.create(
            inspection=inspection,
            category='exterior',
            name='Front bumper',
            condition='minor',
            notes='Small scratch',
        )
        InspectionDamage.objects.create(
            inspection=inspection,
            description='Scratch',
            location='Front bumper',
            severity='minor',
            existed_before_rental=True,
        )
        InspectionDamage.objects.create(
            inspection=inspection,
            description='Dent',
            location='Left door',
            severity='major',
            newly_identified=True,
        )

        self.assertEqual(inspection.items.count(), 1)
        self.assertEqual(inspection.damages.count(), 2)

    def test_post_hire_comparison_identifies_new_damage(self):
        pre = self.inspection()
        InspectionDamage.objects.create(
            inspection=pre,
            description='Scratch',
            location='Front bumper',
            severity='minor',
            existed_before_rental=True,
        )
        post = VehicleInspection.objects.create(
            booking=pre.booking,
            vehicle=self.vehicle,
            inspection_type='post_hire',
            inspector=self.employee,
            odometer_reading=2000,
            status='requires_review',
        )
        InspectionDamage.objects.create(
            inspection=post,
            description='Dent',
            location='Left door',
            severity='major',
            newly_identified=True,
        )

        from .views import _inspection_context
        context = _inspection_context(post)

        self.assertEqual(context['previous'].pk, pre.pk)
        self.assertEqual(len(context['damage_comparison']), 1)
        self.assertFalse(context['damage_comparison'][0]['existing'])

    def test_invalid_photo_rejected(self):
        form = InspectionPhotoForm(data={'category': 'additional', 'description': 'Test'}, files={
            'image': SimpleUploadedFile(
                'not-an-image.txt',
                b'not image data',
                content_type='text/plain',
            )
        })

        self.assertFalse(form.is_valid())

    def test_employee_cannot_create_post_hire_without_pre_hire(self):
        booking = self.booking(status='active')
        self.test_client.force_login(self.employee)

        response = self.test_client.post(reverse('create_inspection'), {
            'booking': booking.pk,
            'vehicle': self.vehicle.pk,
            'inspection_type': 'post_hire',
            'inspection_date': timezone.localtime().strftime('%Y-%m-%d %H:%M'),
            'odometer_reading': '1500',
            'fuel_level': 'half',
            'overall_condition': 'good',
            'status': 'completed',
            'notes': '',
            'roadworthiness_notes': '',
        })

        self.assertEqual(response.status_code, 200)
        self.assertFalse(VehicleInspection.objects.filter(booking=booking).exists())

    def test_admin_approval_locks_inspection_and_employee_cannot_edit(self):
        inspection = self.inspection(status='completed')
        self.test_client.force_login(self.admin)

        approved = self.test_client.post(
            reverse('approve_inspection', args=[inspection.pk])
        )
        self.assertEqual(approved.status_code, 302)
        inspection.refresh_from_db()
        self.assertTrue(inspection.is_locked)

        self.test_client.force_login(self.employee)
        edited = self.test_client.get(
            reverse('edit_inspection', args=[inspection.pk])
        )
        self.assertEqual(edited.status_code, 302)

    def test_pdf_export_returns_professional_pdf(self):
        inspection = self.inspection(status='completed')
        self.test_client.force_login(self.employee)

        response = self.test_client.get(
            reverse('inspection_pdf', args=[inspection.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertTrue(response.content.startswith(b'%PDF'))

    def test_employee_can_delete_unapproved_photograph(self):
        inspection = self.inspection(status='in_progress')
        image_bytes = BytesIO()
        Image.new('RGB', (20, 20), 'white').save(image_bytes, format='JPEG')
        photo = InspectionPhoto.objects.create(
            inspection=inspection,
            image=SimpleUploadedFile(
                'inspection.jpg',
                image_bytes.getvalue(),
                content_type='image/jpeg',
            ),
            uploaded_by=self.employee,
        )
        self.test_client.force_login(self.employee)

        response = self.test_client.post(
            reverse(
                'delete_inspection_photo',
                args=[inspection.pk, photo.pk],
            )
        )

        self.assertEqual(response.status_code, 302)
        self.assertFalse(InspectionPhoto.objects.filter(pk=photo.pk).exists())


class NotificationTests(DragonkiteTestCase):
    def notification(self, recipient=None, event_key='test-event'):
        return Notification.objects.create(
            recipient=recipient or self.employee,
            notification_type='booking',
            title='Booking updated',
            message='A booking was updated.',
            target_url='/bookings/',
            event_key=event_key,
        )

    def test_notification_api_returns_only_current_users_notifications(self):
        own = self.notification()
        self.notification(recipient=self.admin, event_key='admin-only')
        self.test_client.force_login(self.employee)

        response = self.test_client.get(reverse('notifications'))

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['unread_count'], 1)
        self.assertEqual([item['id'] for item in data['notifications']], [own.pk])
        self.assertEqual(
            data['notifications'][0]['read_url'],
            reverse('mark_notification_read', args=[own.pk]),
        )

    def test_notification_api_rejects_non_staff_user(self):
        user = get_user_model().objects.create_user(
            username='unassigned',
            password='Strong-Password-123',
        )
        self.test_client.force_login(user)

        response = self.test_client.get(reverse('notifications'))

        self.assertEqual(response.status_code, 403)

    def test_notification_api_handles_no_notifications(self):
        self.test_client.force_login(self.employee)

        response = self.test_client.get(reverse('notifications'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['notifications'], [])
        self.assertEqual(response.json()['unread_count'], 0)

    def test_mark_individual_notification_read_updates_count(self):
        notification = self.notification()
        self.test_client.force_login(self.employee)

        response = self.test_client.post(
            reverse('mark_notification_read', args=[notification.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.assertEqual(response.json()['unread_count'], 0)
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

    def test_user_cannot_read_another_users_notification(self):
        notification = self.notification(recipient=self.admin)
        self.test_client.force_login(self.employee)

        response = self.test_client.post(
            reverse('mark_notification_read', args=[notification.pk])
        )

        self.assertEqual(response.status_code, 404)

    def test_read_status_persists_when_notifications_are_retrieved_again(self):
        notification = self.notification()
        self.test_client.force_login(self.employee)

        mark_response = self.test_client.post(
            reverse('mark_notification_read', args=[notification.pk])
        )
        get_response = self.test_client.get(reverse('notifications'))

        self.assertEqual(mark_response.status_code, 200)
        self.assertEqual(get_response.status_code, 200)
        self.assertTrue(get_response.json()['notifications'][0]['read'])
        self.assertEqual(get_response.json()['unread_count'], 0)

    def test_notification_without_target_can_be_marked_read(self):
        notification = self.notification()
        notification.target_url = ''
        notification.save(update_fields=['target_url'])
        self.test_client.force_login(self.employee)

        response = self.test_client.post(
            reverse('mark_notification_read', args=[notification.pk])
        )

        self.assertEqual(response.status_code, 200)
        notification.refresh_from_db()
        self.assertIsNotNone(notification.read_at)

    def test_mark_all_notifications_read(self):
        self.notification(event_key='one')
        self.notification(event_key='two')
        self.test_client.force_login(self.employee)

        response = self.test_client.post(reverse('mark_all_notifications_read'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['unread_count'], 0)
        self.assertEqual(
            Notification.objects.filter(
                recipient=self.employee,
                read_at__isnull=True,
            ).count(),
            0,
        )

    def test_notify_staff_deduplicates_repeated_events(self):
        notify_staff(
            'booking',
            'Booking created',
            'A booking was created.',
            'booking-created:999',
            '/bookings/',
        )
        notify_staff(
            'booking',
            'Booking created',
            'A booking was created.',
            'booking-created:999',
            '/bookings/',
        )

        self.assertEqual(
            Notification.objects.filter(event_key='booking-created:999').count(),
            2,
        )

    def test_dashboard_uses_real_unread_count(self):
        self.notification()
        self.test_client.force_login(self.employee)

        response = self.test_client.get(reverse('employee_dashboard'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-notification-count')
        self.assertContains(response, '>1</span>', count=1)

    def test_booking_edit_creates_notification(self):
        booking = self.booking(status='reserved')
        self.test_client.force_login(self.admin)

        response = self.test_client.post(
            reverse('edit_booking', args=[booking.pk]),
            {
                'client': self.client.pk,
                'vehicle': self.vehicle.pk,
                'collection_date': booking.collection_date.strftime('%Y-%m-%d %H:%M'),
                'expected_return': booking.expected_return.strftime('%Y-%m-%d %H:%M'),
                'daily_rate': '5500',
                'destination': 'Nairobi',
                'purpose': 'Business',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(
            Notification.objects.filter(
                event_key__startswith=f'booking-updated:{booking.pk}:'
            ).exists()
        )

    def test_payment_event_creates_notification(self):
        booking = self.booking(status='active')
        self.test_client.force_login(self.employee)

        response = self.test_client.post(reverse('record_payment'), {
            'booking': booking.pk,
            'amount': '1000',
            'method': 'mpesa',
            'reference': 'NOTIFY-001',
        })

        self.assertEqual(response.status_code, 302)
        notification = Notification.objects.get(
            recipient=self.employee,
            event_key__startswith='payment-recorded:',
        )
        self.assertEqual(notification.notification_type, 'payment')
        self.assertEqual(notification.target_url, reverse('payment_list'))

    def test_return_event_creates_notification(self):
        booking = self.booking(status='active')
        self.test_client.force_login(self.employee)

        response = self.test_client.post(reverse('record_return'), {
            'booking': booking.pk,
            'actual_return': timezone.localtime(
                booking.collection_date + timedelta(hours=1)
            ).strftime('%Y-%m-%d %H:%M'),
            'late_fee': '',
            'condition_notes': 'No damage',
        })

        self.assertEqual(response.status_code, 302)
        notification = Notification.objects.get(
            recipient=self.employee,
            event_key=f'booking-returned:{booking.pk}',
        )
        self.assertEqual(notification.notification_type, 'return')
        self.assertEqual(notification.target_url, reverse('returns_list'))

    def test_inspection_event_creates_notification(self):
        booking = self.booking(status='active')
        self.test_client.force_login(self.employee)
        data = {
            'booking': booking.pk,
            'vehicle': self.vehicle.pk,
            'inspection_type': 'pre_hire',
            'inspection_date': timezone.localtime().strftime('%Y-%m-%d %H:%M'),
            'odometer_reading': '1000',
            'fuel_level': 'full',
            'overall_condition': 'good',
            'status': 'completed',
            'notes': '',
            'roadworthiness_notes': '',
            'damage-TOTAL_FORMS': '3',
            'damage-INITIAL_FORMS': '0',
            'damage-MIN_NUM_FORMS': '0',
            'damage-MAX_NUM_FORMS': '1000',
        }
        for category, names in INSPECTION_CHECKLIST.items():
            for name in names:
                key = f"item_{category}_{slugify(name)}"
                data[key] = 'good'

        response = self.test_client.post(reverse('create_inspection'), data)

        self.assertEqual(response.status_code, 302)
        inspection = VehicleInspection.objects.get(booking=booking)
        notification = Notification.objects.get(
            recipient=self.employee,
            event_key=f'inspection-created:{inspection.pk}',
        )
        self.assertEqual(notification.notification_type, 'inspection')
        self.assertEqual(
            notification.target_url,
            reverse('inspection_detail', args=[inspection.pk]),
        )

    def test_overdue_return_sync_creates_notification(self):
        booking = self.booking(
            status='active',
            collection_date=self.now - timedelta(days=3),
            expected_return=self.now - timedelta(days=1),
        )

        sync_operational_notifications()

        notification = Notification.objects.get(
            recipient=self.employee,
            event_key=f'return-overdue:{booking.pk}:{booking.expected_return.date()}',
        )
        self.assertEqual(notification.notification_type, 'return')
        self.assertEqual(notification.target_url, reverse('returns_list'))
