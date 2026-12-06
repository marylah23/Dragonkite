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
    path('search/', views.search, name='search'),
    path('help/', views.help_page, name='help_page'),
    path('employee/', views.employee_dashboard, name='employee_dashboard'),
    path('payments/', views.payment_list, name='payment_list'),
    path('payments/new/', views.record_payment, name='record_payment'),
    path('returns/', views.returns_list, name='returns_list'),
    path('returns/new/', views.record_return, name='record_return'),
    path('clients/', views.client_list, name='client_list'),
    path('clients/new/', views.register_client, name='register_client'),
    path('clients/<int:pk>/edit/', views.edit_client, name='edit_client'),
    path('vehicles/', views.vehicle_list, name='vehicle_list'),
    path('vehicles/new/', views.register_vehicle, name='register_vehicle'),
    path('vehicles/<int:pk>/agreement/', views.edit_agreement, name='edit_agreement'),
    path('owners/', views.owner_list, name='owner_list'),
    path('owners/new/', views.register_owner, name='register_owner'),
    path('staff/', views.staff_list, name='staff_list'),
    path('staff/new/', views.register_staff, name='register_staff'),
    path('staff/<int:pk>/toggle/', views.toggle_staff, name='toggle_staff'),
    path('staff/<int:pk>/password/', views.reset_staff_password, name='reset_staff_password'),
    path('reports/', views.reports, name='reports'),
    path('reports/download/', views.report_csv, name='report_csv'),
    path('bookings/', views.booking_list, name='booking_list'),
    path('bookings/new/', views.new_booking, name='new_booking'),
    path('bookings/<int:pk>/edit/', views.edit_booking, name='edit_booking'),
    path('bookings/<int:pk>/pickup/', views.pick_up_booking, name='pick_up_booking'),
    path('bookings/<int:pk>/cancel/', views.cancel_booking, name='cancel_booking'),
    path('administrator/', views.admin_dashboard, name='admin_dashboard'),
    path('expenses/new/', views.record_expense, name='record_expense'),
]