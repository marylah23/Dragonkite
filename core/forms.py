from django import forms
from django.utils import timezone

from .models import Booking, Payment


class PaymentForm(forms.ModelForm):
    class Meta:
        model = Payment
        fields = ['booking', 'amount', 'method', 'reference']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['booking'].queryset = (
            Booking.objects.filter(status__in=['active', 'returned'])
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