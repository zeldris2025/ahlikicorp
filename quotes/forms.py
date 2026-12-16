from django import forms
from .models import Quote
from core.models import Location

class QuoteRequestForm(forms.ModelForm):
    class Meta:
        model = Quote
        fields = ('customer_name', 'company', 'email', 'phone', 'delivery_location', 'delivery_address', 'notes')
        widgets = {
            'customer_name': forms.TextInput(attrs={'class': 'w-full px-4 py-2 border border-gray-300 rounded-lg', 'placeholder': 'Full Name', 'required': True}),
            'company': forms.TextInput(attrs={'class': 'w-full px-4 py-2 border border-gray-300 rounded-lg', 'placeholder': 'Company Name'}),
            'email': forms.EmailInput(attrs={'class': 'w-full px-4 py-2 border border-gray-300 rounded-lg', 'placeholder': 'Email', 'required': True}),
            'phone': forms.TextInput(attrs={'class': 'w-full px-4 py-2 border border-gray-300 rounded-lg', 'placeholder': 'Phone Number', 'required': True}),
            'delivery_location': forms.Select(attrs={'class': 'w-full px-4 py-2 border border-gray-300 rounded-lg'}),
            'delivery_address': forms.Textarea(attrs={'class': 'w-full px-4 py-2 border border-gray-300 rounded-lg', 'rows': 3, 'placeholder': 'Delivery Address (optional)'}),
            'notes': forms.Textarea(attrs={'class': 'w-full px-4 py-2 border border-gray-300 rounded-lg', 'rows': 3, 'placeholder': 'Special notes or requests'}),
        }
