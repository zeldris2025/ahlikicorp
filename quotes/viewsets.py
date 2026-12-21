from rest_framework import viewsets
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAuthenticated

from accounts.permissions import is_finance
from rest_framework.decorators import action
from rest_framework.response import Response
from .models import Quote
from .serializers import QuoteSerializer

class FinanceOrReadOnly(BasePermission):
    """Customers may read their own quotes; only Finance and Admin may
    create, change, delete or mark them quoted, accepted or rejected."""

    def has_permission(self, request, view):
        return request.method in SAFE_METHODS or is_finance(request.user)


class QuoteViewSet(viewsets.ModelViewSet):
    serializer_class = QuoteSerializer
    permission_classes = [IsAuthenticated, FinanceOrReadOnly]

    def get_queryset(self):
        user = self.request.user
        if is_finance(user):
            return Quote.objects.all().select_related('customer', 'delivery_location').prefetch_related('items')
        return user.quotes.all().select_related('customer', 'delivery_location').prefetch_related('items')

    @action(detail=True, methods=['post'])
    def mark_quoted(self, request, pk=None):
        quote = self.get_object()
        quote.status = Quote.Status.QUOTED
        quote.save()
        return Response({'status': 'Quote marked as quoted'})

    @action(detail=True, methods=['post'])
    def mark_accepted(self, request, pk=None):
        quote = self.get_object()
        quote.status = Quote.Status.ACCEPTED
        quote.save()
        return Response({'status': 'Quote accepted'})

    @action(detail=True, methods=['post'])
    def mark_rejected(self, request, pk=None):
        quote = self.get_object()
        quote.status = Quote.Status.REJECTED
        quote.save()
        return Response({'status': 'Quote rejected'})
