from django.urls import path
from . import views

urlpatterns = [
    path('', views.landing, name='landing'),
    path('employee/', views.employee_dashboard, name='employee_dashboard'),
    path('administrator/', views.admin_dashboard, name='admin_dashboard'),
]