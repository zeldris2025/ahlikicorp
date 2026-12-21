from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import CreateView, DetailView

from accounts.permissions import VerifiedCustomerMixin, is_finance

from .email import notify_finance_team, send_quote_confirmation_email
from .forms import QuoteRequestForm
from .models import Quote


class QuoteCreateView(VerifiedCustomerMixin, CreateView):
    model = Quote
    form_class = QuoteRequestForm
    template_name = 'quotes/create.html'

    def form_valid(self, form):
        quote = form.save(commit=False)
        quote.customer = self.request.user if self.request.user.is_authenticated else None
        quote.save()
        send_quote_confirmation_email(quote)
        notify_finance_team(quote)
        messages.success(self.request, f'Quote {quote.reference} submitted successfully!')
        return redirect('quotes:confirmation', pk=quote.pk)

class QuoteConfirmationView(VerifiedCustomerMixin, DetailView):
    model = Quote
    template_name = 'quotes/confirmation.html'
    context_object_name = 'quote'

    def get_queryset(self):
        # Quote numbers count up, so without this anyone signed in could read
        # other customers' quotes by changing the number in the address.
        if is_finance(self.request.user):
            return Quote.objects.all()
        return Quote.objects.filter(customer=self.request.user)
