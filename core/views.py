from django.shortcuts import render


def landing(request):
    return render(request, 'core/landing.html')

def employee_dashboard(request):
    return render(request, 'core/employee_dashboard.html')

# Create your views here.
