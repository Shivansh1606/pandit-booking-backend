class PrivateResponseMiddleware:
    """Never cache tokens, account details, or protected document responses."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if request.path.startswith(("/api/v1/auth/", "/api/v1/pandits/me/", "/api/v1/pandits/documents/", "/api/v1/bookings/", "/api/v1/schedule/", "/api/v1/availability/", "/api/v1/dashboards/", "/admin/")):
            response["Cache-Control"] = "private, no-store"
            response["Pragma"] = "no-cache"
            response["X-Content-Type-Options"] = "nosniff"
        return response
