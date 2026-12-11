from django import forms
from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import UserCreationForm
from django.utils import timezone

from .models import (
    Booking,
    Client,
    Expense,
    InspectionDamage,
    InspectionPhoto,
    Payment,
    Vehicle,
    VehicleInspection,
)


INSPECTION_CHECKLIST = {
    'exterior': [
        'Front bumper', 'Rear bumper', 'Bonnet', 'Roof', 'Windscreen',
        'Rear window', 'Front headlights', 'Rear lights', 'Side mirrors',
        'Front doors', 'Rear doors', 'Vehicle body panels', 'Tyres',
        'Wheels and rims', 'Number plates',
    ],
    'interior': [
        'Dashboard', 'Seats', 'Seat belts', 'Steering wheel', 'Floor mats',
        'Air conditioning', 'Audio system', 'Windows', 'Door locks',
        'Interior lights', 'Boot or luggage compartment', 'Spare tyre',
        'Jack and wheel spanner', 'Other supplied accessories',
    ],
    'mechanical': [
        'Engine condition', 'Brakes', 'Steering', 'Transmission', 'Battery',
        'Warning lights', 'Wipers', 'Indicators', 'Horn',
        'General roadworthiness observations',
    ],
}


class ClientForm(forms.ModelForm):
    class Meta:
        model = Client
        fields = ['full_name', 'phone', 'email', 'id_number', 'driving_licence_number']

    def clean_id_number(self):
        id_number = self.cleaned_data['id_number'].strip()
        if Client.objects.filter(id_number__iexact=id_number).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError(
                'A client with this ID number is already registered. Choose them when creating the booking.'
            )
        return id_number


class BookingForm(forms.ModelForm):
    class Meta:
        model = Booking
        fields = ['client', 'vehicle', 'collection_date', 'expected_return', 'daily_rate', 'destination', 'purpose']
        labels = {
            'destination': 'Where is the client going?',
            'purpose': 'What will they be doing?',
        }
        help_texts = {
            'collection_date': 'Format: 2026-12-02 14:30',
            'expected_return': 'Format: 2026-12-05 12:00',
            'daily_rate': 'KSh per day, agreed with this client',
            'destination': 'Town or place, for example Mombasa',
            'purpose': 'For example: wedding, business trip, safari, airport transfer',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['collection_date'].initial = timezone.localtime().strftime('%Y-%m-%d %H:%M')
        self.fields['client'].queryset = Client.objects.order_by('full_name')
        self.fields['destination'].required = True
        self.fields['purpose'].required = True

        # Latest end date of any reserved or active booking, for each vehicle
        latest_end = {}
        taken = Booking.objects.filter(status__in=['reserved', 'active']).order_by('expected_return')
        for b in taken:
            latest_end[b.vehicle_id] = b.expected_return

        def vehicle_label(v):
            name = f"{v.registration_number} · {v.make} {v.model_name}"
            end = latest_end.get(v.id)
            if end:
                return f"{name} — booked until {timezone.localtime(end):%d %b %H:%M}"
            return f"{name} — available"

        self.fields['vehicle'].label_from_instance = vehicle_label


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ['booking', 'amount', 'method', 'reference']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['booking'].queryset = (
            Booking.objects.filter(status__in=['reserved', 'active', 'returned'])
            .select_related('client', 'vehicle')
            .prefetch_related('payments')
            .order_by('-collection_date')
        )
        self.fields['booking'].label_from_instance = lambda b: (
            f"{b.client} · {b.vehicle} · from "
            f"{timezone.localtime(b.collection_date):%d %b} "
            f"(balance KSh {b.balance:,.0f})"
        )

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount <= 0:
            raise forms.ValidationError('The amount must be more than zero.')
        return amount

    def clean(self):
        cleaned = super().clean()
        booking = cleaned.get('booking')
        amount = cleaned.get('amount')
        if booking and amount and amount > booking.balance:
            raise forms.ValidationError(
                f'This is more than the balance of KSh {booking.balance:,.0f}.'
            )
        return cleaned


class ReturnForm(forms.Form):
    booking = forms.ModelChoiceField(queryset=Booking.objects.none())
    actual_return = forms.DateTimeField(
        label='Returned on',
        initial=lambda: timezone.localtime().strftime('%Y-%m-%d %H:%M'),
        help_text='Format: 2026-12-02 14:30',
    )
    late_fee = forms.DecimalField(
        label='Late fee for extra hours (KSh)',
        required=False,
        min_value=0,
        max_digits=10,
        decimal_places=2,
        help_text='Leave empty if none. Full days late are charged automatically at the daily rate, so only enter a fee for the extra hours.',
    )
    condition_notes = forms.CharField(
        label='Vehicle condition / damage notes',
        widget=forms.Textarea(attrs={'rows': 3}),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['booking'].queryset = (
            Booking.objects.filter(status='active')
            .select_related('client', 'vehicle')
            .order_by('expected_return')
        )
        self.fields['booking'].label_from_instance = lambda b: (
            f"{b.client} · {b.vehicle} · due "
            f"{timezone.localtime(b.expected_return):%d %b %H:%M}"
        )

    def clean(self):
        cleaned = super().clean()
        booking = cleaned.get('booking')
        returned = cleaned.get('actual_return')
        if booking and returned and returned <= booking.collection_date:
            raise forms.ValidationError('The return must be after the collection date.')
        return cleaned


class ExpenseForm(forms.ModelForm):
    class Meta:
        model = Expense
        fields = ['vehicle', 'category', 'amount', 'date', 'description']
        help_texts = {'date': 'Format: 2026-12-03'}

    def clean_amount(self):
        amount = self.cleaned_data['amount']
        if amount <= 0:
            raise forms.ValidationError('The amount must be more than zero.')
        return amount


class StaffForm(UserCreationForm):
    first_name = forms.CharField(max_length=150, label='First name')
    last_name = forms.CharField(max_length=150, label='Last name')
    role = forms.ChoiceField(choices=[('Employee', 'Employee'), ('Administrator', 'Administrator')])

    class Meta(UserCreationForm.Meta):
        model = get_user_model()
        fields = ('first_name', 'last_name', 'username')


class VehicleForm(forms.ModelForm):
    class Meta:
        model = Vehicle
        fields = ['registration_number', 'make', 'model_name', 'owner']

    def clean_registration_number(self):
        reg = self.cleaned_data['registration_number'].strip().upper()
        if Vehicle.objects.filter(registration_number__iexact=reg).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError('A vehicle with this registration number already exists.')
        return reg


class RoleForm(forms.Form):
    role = forms.ChoiceField(choices=[('Employee', 'Employee'), ('Administrator', 'Administrator')])


class VoidPaymentForm(forms.Form):
    reason = forms.CharField(
        max_length=200,
        label='Why is this payment being voided?',
        help_text='For example: wrong amount typed, wrong booking, duplicate entry.',
    )


class VehicleInspectionForm(forms.ModelForm):
    class Meta:
        model = VehicleInspection
        fields = [
            'booking', 'vehicle', 'inspection_type', 'inspection_date',
            'odometer_reading', 'fuel_level', 'overall_condition',
            'status', 'notes', 'roadworthiness_notes',
        ]
        labels = {
            'inspection_date': 'Inspection date and time',
            'odometer_reading': 'Odometer reading',
            'fuel_level': 'Fuel level',
            'roadworthiness_notes': 'Visual mechanical / roadworthiness observations',
        }
        help_texts = {
            'roadworthiness_notes': (
                'Record visual observations only. This is not a certified mechanical examination.'
            ),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['booking'].queryset = Booking.objects.select_related(
            'client', 'vehicle'
        ).order_by('-collection_date')
        self.fields['booking'].label_from_instance = lambda b: (
            f"{b.reference if hasattr(b, 'reference') else b.pk} · "
            f"{b.client.full_name} · {b.vehicle.registration_number}"
        )
        self.fields['vehicle'].queryset = Vehicle.objects.select_related('owner').order_by(
            'registration_number'
        )
        self.fields['status'].choices = [
            ('pending', 'Pending'),
            ('in_progress', 'In Progress'),
            ('completed', 'Completed'),
            ('requires_review', 'Requires Review'),
        ]
        if not self.instance.pk:
            self.fields['status'].initial = 'in_progress'

    def clean(self):
        cleaned = super().clean()
        booking = cleaned.get('booking')
        vehicle = cleaned.get('vehicle')
        inspection_type = cleaned.get('inspection_type')
        if booking and vehicle and booking.vehicle_id != vehicle.pk:
            raise ValidationError(
                'The selected vehicle does not belong to the selected booking.'
            )
        if booking and inspection_type == 'post_hire':
            pre = VehicleInspection.objects.filter(
                booking=booking,
                inspection_type='pre_hire',
            )
            if self.instance.pk:
                pre = pre.exclude(pk=self.instance.pk)
            if not pre.exists():
                raise ValidationError(
                    'A pre-hire inspection must exist before creating a post-hire inspection.'
                )
        return cleaned


class InspectionDamageForm(forms.ModelForm):
    class Meta:
        model = InspectionDamage
        fields = [
            'description', 'location', 'severity',
            'existed_before_rental', 'newly_identified', 'remarks',
        ]
        widgets = {
            'description': forms.TextInput(attrs={'placeholder': 'Describe the damage'}),
            'location': forms.TextInput(attrs={'placeholder': 'For example: front left door'}),
            'remarks': forms.Textarea(attrs={'rows': 3}),
        }


class InspectionPhotoForm(forms.ModelForm):
    class Meta:
        model = InspectionPhoto
        fields = ['image', 'category', 'description']

    def clean_image(self):
        image = self.cleaned_data.get('image')
        if not image:
            return image
        allowed_types = {'image/jpeg', 'image/png', 'image/webp'}
        if getattr(image, 'content_type', None) not in allowed_types:
            raise ValidationError('Upload a JPEG, PNG or WebP photograph.')
        if image.size > 10 * 1024 * 1024:
            raise ValidationError('Photographs must be 10 MB or smaller.')
        return image


class BookingExtensionForm(forms.ModelForm):
    class Meta:
        model = Booking
        fields = ['expected_return']
        labels = {'expected_return': 'New return date and time'}
        help_texts = {'expected_return': 'Format: 2026-12-12 12:00. Must be later than the current return date.'}

    def clean_expected_return(self):
        new_return = self.cleaned_data['expected_return']
        if new_return <= self.instance.expected_return:
            raise forms.ValidationError('The new return date must be later than the current one.')
        return new_return  