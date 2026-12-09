# Dragonkite Car Hire Management System

Dragonkite is a Django-based operations and financial management system for Dragon Kite Kenya Ltd. It supports daily vehicle hire activities for employees and provides administrators with vehicle ownership agreements, expenses, staff management, financial reporting, and CSV exports.

## Overview

Dragonkite manages the complete lifecycle of a vehicle booking:

1. Register an owner and vehicle.
2. Register a client.
3. Create a reserved or active booking.
4. Record a reservation deposit or rental payment.
5. Mark a reserved vehicle as collected.
6. Record the vehicle's return and condition.
7. Track late fees and vehicle expenses.
8. Calculate owner payouts and monthly profitability.

The application uses a server-rendered Django interface with role-based employee and administrator dashboards.

## Features

### Daily operations

- Employee and administrator sign-in
- Client registration and management
- Vehicle fleet and availability views
- Booking, reservation, pickup, return, and cancellation workflows
- Reservation and rental payment recording
- Payment search and administrator-controlled payment voiding
- Vehicle return notes and late-return information
- Search across clients, vehicles, and bookings
- Password changes and administrator password resets

### Administration and finance

- Vehicle owner registration and management
- Owner agreements based on:
  - fixed amount per rental day
  - fixed monthly amount
  - percentage of rental income
- Vehicle expense recording, editing, and deletion
- Monthly rental revenue and expense reports
- Owner payout summaries
- Outstanding booking balances
- Late-fee and car-wash fee reporting
- Monthly report CSV downloads
- Staff account creation, role changes, activation, and deactivation

## Technology Stack

- Python
- Django 6.1
- SQLite for local development
- PostgreSQL-compatible deployment configuration
- Django templates
- HTML and CSS
- WhiteNoise for static-file delivery
- Gunicorn for WSGI deployment
- `dj-database-url` for database configuration

## Project Structure

```text
Dragonkite/
├── config/
│   ├── settings.py       # Django project configuration
│   ├── urls.py           # Root URL configuration
│   ├── wsgi.py           # WSGI application entry point
│   └── asgi.py           # ASGI application entry point
├── core/
│   ├── forms.py          # Client, vehicle, booking, payment, and staff forms
│   ├── models.py         # Core business and database models
│   ├── services.py       # Shared availability and booking conflict logic
│   ├── views.py          # Application workflows and reporting
│   ├── urls.py           # Application routes
│   ├── tests.py          # Django automated tests
│   ├── migrations/       # Database migrations
│   ├── static/core/      # CSS and logo assets
│   └── templates/core/   # Server-rendered application pages
├── manage.py
├── requirements.txt
└── README.md
```

## Core Models

The application models the following data relationships:

- `Owner` owns one or more `Vehicle` records.
- `Vehicle` has an optional `OwnerAgreement`.
- `Vehicle` can have many `Booking` and `Expense` records.
- `Client` can have many `Booking` records.
- `Booking` belongs to both a client and a vehicle.
- `Payment` belongs to a booking and records the user who recorded or voided it.
- `Expense` belongs to a vehicle and records the user who entered it.

Booking statuses are:

- Reserved
- Active
- Returned
- Cancelled

## Local Development

### Prerequisites

- Python 3.14 or a compatible supported Python runtime
- A virtual environment tool
- PowerShell on Windows

### 1. Create and activate a virtual environment

From the project directory:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 2. Install dependencies

```powershell
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### 3. Configure the local environment

Local development uses SQLite when no external database URL is configured.

Set environment variables only in the current PowerShell session:

```powershell
$env:DJANGO_DEBUG = "True"
```

For production-style execution, provide the required deployment settings through the hosting environment rather than committing them to source control.

Environment and deployment configuration is documented in [config/settings.py](config/settings.py).

### 4. Initialize the database

```powershell
python manage.py migrate
```

Create an initial administrator account:

```powershell
python manage.py createsuperuser
```

### 5. Start the development server

```powershell
python manage.py runserver
```

Open:

```text
http://127.0.0.1:8000/
```

## Database Configuration

When no external database URL is supplied, Django uses `db.sqlite3` in the project directory.

For a hosted database, set `DATABASE_URL` in the deployment environment using the appropriate database URL format.

Before applying a new migration to an existing database, take a verified backup and run the migration plan first:

```powershell
python manage.py migrate --plan
```

The database migration should be reviewed by a database administrator if the application is storing live financial or booking records.

## Running Tests

Run the complete Django test suite:

```powershell
python manage.py test
```

Run only the core application tests:

```powershell
python manage.py test core
```

Run Django project checks:

```powershell
python manage.py check
```

The tests cover availability, booking overlap, booking lifecycle, payments, voids, balances, and financial reporting calculations.

## Static Files

Static assets are stored in:

```text
core/static/core/
```

WhiteNoise is used for static-file delivery. Before deployment, collect static assets:

```powershell
python manage.py collectstatic --noinput
```

Static assets include:

- Dashboard CSS
- Landing-page CSS
- The Dragonkite logo

The project does not currently contain a dedicated uploaded-media system for vehicle photographs.

## URL Structure

Main application areas include:

- `/` — landing page
- `/login/employee/` — employee sign-in
- `/login/administrator/` — administrator sign-in
- `/employee/` — employee dashboard
- `/administrator/` — administrator dashboard
- `/clients/` — client management
- `/vehicles/` — vehicle inventory
- `/bookings/` — booking management
- `/payments/` — payment management
- `/returns/` — pickups and returns
- `/owners/` — owners and agreements
- `/reports/` — monthly financial reports
- `/staff/` — staff account management
- `/expenses/` — vehicle expenses
- `/admin/` — Django administration

## Roles

### Employee

Employees can manage:

- Clients
- Bookings
- Vehicle collections
- Returns
- Payments
- Operational searches

### Administrator

Administrators can use employee workflows and additionally manage:

- Vehicle and owner records
- Owner agreements
- Expenses
- Staff accounts
- Payment voiding
- Active booking cancellations
- Financial reports and CSV exports

## Reporting

Monthly reports calculate:

- Rental revenue
- Owner payouts
- Vehicle expenses
- Net profit
- Money collected
- Late charges
- Payments grouped by method

Revenue is reported by the month when a rental starts. Collected payments are reported by the month when payment was received.

Vehicles without owner agreements are visibly marked and excluded from profit calculations until an agreement is set.

## Production Notes

- Provide the production database through `DATABASE_URL`.
- Configure production-only Django settings through the deployment environment.
- Back up the database before migrations.
- Use HTTPS in production.
- Configure static-file hosting or WhiteNoise according to the deployment platform.
- Review all migrations against a staging copy of the real database before applying them to production.
- Use a production-capable database for concurrent operations.
- Verify backups and restores before releasing financial workflows.

## Development Guidelines

- Keep booking availability rules in [core/services.py](core/services.py).
- Keep booking and financial calculations in model properties or shared service functions.
- Use Django transactions for state-changing financial operations.
- Reuse existing Django templates and the Charcoal & Amber design language.
- Add a focused test for any new booking, payment, or reporting behavior.
- Use migrations for every database schema change.
- Do not delete or silently rewrite existing booking, payment, or expense records.

## License

License terms have not been specified in the repository. Do not distribute the project externally until an appropriate license is selected.
