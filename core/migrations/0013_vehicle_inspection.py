import django.db.models.deletion
import django.utils.timezone
from django.conf import settings
from django.db import migrations, models


def set_initial_inspection_permissions(apps, schema_editor):
    Group = apps.get_model('auth', 'Group')
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')

    for group_name in ('Employee', 'Administrator'):
        group, _ = Group.objects.get_or_create(name=group_name)
        if group_name == 'Administrator':
            content_types = ContentType.objects.filter(app_label='core', model__in=[
                'vehicleinspection', 'inspectionitem', 'inspectiondamage',
                'inspectionphoto', 'inspectionauditlog',
            ])
            group.permissions.add(*Permission.objects.filter(content_type__in=content_types))


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0012_database_integrity'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='VehicleInspection',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('reference', models.CharField(editable=False, max_length=30, unique=True)),
                ('inspection_type', models.CharField(choices=[('pre_hire', 'Pre-Hire Inspection'), ('post_hire', 'Post-Hire Inspection')], max_length=20)),
                ('inspection_date', models.DateTimeField(default=django.utils.timezone.now)),
                ('odometer_reading', models.PositiveIntegerField(blank=True, null=True)),
                ('fuel_level', models.CharField(blank=True, choices=[('full', 'Full'), ('three_quarters', '3/4'), ('half', '1/2'), ('quarter', '1/4'), ('empty', 'Empty')], max_length=20)),
                ('overall_condition', models.CharField(choices=[('excellent', 'Excellent'), ('good', 'Good'), ('fair', 'Fair'), ('poor', 'Poor')], default='good', max_length=20)),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('in_progress', 'In Progress'), ('completed', 'Completed'), ('requires_review', 'Requires Review'), ('approved', 'Approved')], default='pending', max_length=20)),
                ('notes', models.TextField(blank=True)),
                ('roadworthiness_notes', models.TextField(blank=True, help_text='Visual observations only; not a certified mechanical examination.')),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('approved_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('approved_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='approved_vehicle_inspections', to=settings.AUTH_USER_MODEL)),
                ('booking', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='inspections', to='core.booking')),
                ('inspector', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='vehicle_inspections', to=settings.AUTH_USER_MODEL)),
                ('reviewed_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='reviewed_vehicle_inspections', to=settings.AUTH_USER_MODEL)),
                ('vehicle', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='inspections', to='core.vehicle')),
            ],
            options={'ordering': ['-inspection_date', '-pk']},
        ),
        migrations.CreateModel(
            name='InspectionItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('category', models.CharField(choices=[('exterior', 'Exterior'), ('interior', 'Interior'), ('mechanical', 'Mechanical / Operational')], max_length=20)),
                ('name', models.CharField(max_length=100)),
                ('condition', models.CharField(choices=[('good', 'Good condition'), ('minor', 'Minor damage'), ('major', 'Major damage'), ('na', 'Not applicable')], max_length=20)),
                ('notes', models.TextField(blank=True)),
                ('inspection', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='items', to='core.vehicleinspection')),
            ],
            options={'ordering': ['category', 'name']},
        ),
        migrations.CreateModel(
            name='InspectionDamage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('description', models.CharField(max_length=300)),
                ('location', models.CharField(max_length=100)),
                ('severity', models.CharField(choices=[('minor', 'Minor'), ('major', 'Major'), ('critical', 'Critical')], max_length=20)),
                ('existed_before_rental', models.BooleanField(default=False)),
                ('newly_identified', models.BooleanField(default=False)),
                ('remarks', models.TextField(blank=True)),
                ('inspection', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='damages', to='core.vehicleinspection')),
            ],
        ),
        migrations.CreateModel(
            name='InspectionPhoto',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('image', models.ImageField(upload_to='inspection-photos/')),
                ('category', models.CharField(choices=[('front', 'Front view'), ('rear', 'Rear view'), ('left', 'Left side'), ('right', 'Right side'), ('interior', 'Interior'), ('dashboard', 'Dashboard and odometer'), ('existing_damage', 'Existing damage'), ('new_damage', 'Newly identified damage'), ('additional', 'Additional photographs')], default='additional', max_length=30)),
                ('description', models.CharField(blank=True, max_length=200)),
                ('uploaded_at', models.DateTimeField(auto_now_add=True)),
                ('inspection', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='photos', to='core.vehicleinspection')),
                ('uploaded_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name='InspectionAuditLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('action', models.CharField(max_length=100)),
                ('details', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now=True)),
                ('inspection', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='audit_logs', to='core.vehicleinspection')),
                ('user', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
            options={'ordering': ['-created_at']},
        ),
        migrations.AddConstraint(
            model_name='vehicleinspection',
            constraint=models.UniqueConstraint(fields=('booking', 'inspection_type'), name='unique_inspection_per_booking_type'),
        ),
        migrations.AddConstraint(
            model_name='inspectionitem',
            constraint=models.UniqueConstraint(fields=('inspection', 'category', 'name'), name='unique_inspection_checklist_item'),
        ),
        migrations.AddIndex(
            model_name='vehicleinspection',
            index=models.Index(fields=['vehicle', 'inspection_date'], name='inspection_vehicle_date_idx'),
        ),
        migrations.AddIndex(
            model_name='vehicleinspection',
            index=models.Index(fields=['status', 'inspection_type'], name='inspection_status_type_idx'),
        ),
        migrations.RunPython(set_initial_inspection_permissions, migrations.RunPython.noop),
    ]
