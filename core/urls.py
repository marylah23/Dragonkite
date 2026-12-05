from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path('', views.landing, name='landing'),
    path(
        'login/employee/',
        auth_views.LoginView.as_view(
            template_name='core/login.html',
            extra_context={'role': 'Employee'},
        ),
        name='login',
    ),
    path(
        'login/administrator/',
        auth_views.LoginView.as_view(
            template_name='core/login.html',
            extra_context={'role': 'Administrator'},
        ),
        name='login_admin',
    ),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('after-login/', views.after_login, name='after_login'),
    path('employee/', views.employee_dashboard, name='employee_dashboard'),
    path('payments/new/', views.record_payment, name='record_payment'),
    path('returns/new/', views.record_return, name='record_return'),
    path('clients/new/', views.register_client, name='register_client'),
    path('bookings/new/', views.new_booking, name='new_booking'),
    path('administrator/', views.admin_dashboard, name='admin_dashboard'),
    path('expenses/new/', views.record_expense, name='record_expense'),
]