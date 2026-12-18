# Hotel Automation System

## Overview

The **Hotel Automation System** is a Python-based automation application designed to handle routine hotel operations through REST API integration.

The system communicates with a hotel management API, retrieves real-time hotel information, processes bookings and events, and makes operational decisions based on predefined business rules.

The goal is to reduce repetitive manual work, improve operational efficiency, and ensure that hotel activities are handled consistently.

## Problem Statement

Hotels manage several operations simultaneously, including:

- Guest bookings and cancellations
- Room allocation and availability
- Guest check-ins and check-outs
- Housekeeping and room cleaning
- Maintenance requests
- Guest communication

Handling these operations manually can be time-consuming and may lead to errors, delays, or unsuitable room assignments.

This project addresses these challenges by automating important hotel workflows through a Python application.

## Technology Stack

| Technology | Purpose |
|---|---|
| Python | Core application logic and automation |
| Requests | REST API communication |
| JSON | Processing API responses and structured data |
| Logging | Tracking application activity and errors |
| Python-dotenv | Managing environment variables |

### Why Python?

Python was selected because of its simple syntax, extensive library support, and suitability for API integration, automation, and implementing business logic.

## Features

### 1. Hotel Information Retrieval
- Retrieves hotel status through API endpoints.
- Fetches room and booking information.
- Processes booking and room details.

### 2. Room Management
- Identifies occupied, available, clean, and dirty rooms.
- Checks room suitability before allocation.
- Considers room types and floor restrictions.
- Prevents inspection-reserved rooms from being used for normal allocation.

### 3. Booking Management
- Identifies pending bookings.
- Validates room and booking information.
- Generates room allocation decisions.
- Avoids assigning unsuitable rooms when availability is limited.

### 4. Housekeeping Automation
- Identifies empty rooms requiring cleaning.
- Checks room availability before preparing cleaning actions.
- Prioritizes cleaning based on operational requirements.

### 5. Event Processing
- Includes handling logic for hotel events such as booking updates, arrivals, checkouts, and incoming messages.
- Maintains processing state to help avoid repeated operations.

### 6. Guest Communication and Maintenance
- Includes logic for categorizing and handling guest messages.
- Supports escalation of sensitive requests.
- Handles maintenance-related requests and repair actions.

### 7. Error Handling and State Management
- Implements retry handling for temporary API errors.
- Uses logging to track application activity.
- Maintains application state across execution cycles.

### 8. Dry-Run Mode
- Allows proposed API actions to be previewed without executing them.
- Helps test application decisions safely before live execution.

## Project Structure

```text
hotel-automation/
│
├── main.py              # Main application and automation logic
├── requirements.txt     # Python dependencies
├── .env.example         # Example environment configuration
├── .gitignore           # Files excluded from Git
└── README.md            # Project documentation
```

## Setup and Installation

### Prerequisites

- Python 3.10 or later
- pip
- Git

### 1. Clone the repository

```bash
git clone YOUR_GITHUB_REPOSITORY_URL
cd hotel-automation
```

### 2. Create a virtual environment

Windows:

```powershell
python -m venv .venv
.venv\Scripts\activate
```

Linux/macOS:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment variables

Create a `.env` file in the project root:

```env
HOTEL_API_KEY=your_api_key_here
```

Keep your actual API credentials private. Never commit the `.env` file to GitHub.

### 5. Run the application

```bash
python main.py
```

## Execution Modes

The application supports two execution modes.

**Dry-Run Mode**

```python
LIVE_MODE = False
```

In this mode, the application retrieves information, evaluates operational conditions, and displays proposed API actions without executing them.

**Live Mode**

```python
LIVE_MODE = True
```

In this mode, the application can execute supported operations through the hotel API.

Live mode should only be used when the application configuration and execution logic have been verified.

## Business Value

This project demonstrates how hotel operations can benefit from automation.

Potential benefits include:

- Reduced repetitive manual work.
- More consistent room allocation decisions.
- Better coordination of housekeeping activities.
- Faster identification of maintenance requirements.
- Improved handling of guest requests.
- Reduced risk of operational mistakes through validation and business rules.

## Future Improvements

- More advanced scheduling and housekeeping optimization.
- Improved event monitoring and processing.
- Enhanced reporting and operational analytics.
- More comprehensive automated testing.
- Improved monitoring of API failures and execution status.

## Conclusion

The Hotel Automation System demonstrates the practical application of Python, REST APIs, and business-rule-based automation to a real-world hotel management problem.

Building this project provided hands-on experience in API integration, structured data processing, error handling, state management, and designing automation workflows.

---

**Developed by:** Apurva Prasad

**Project:** Hotel Automation System
