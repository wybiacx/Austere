class ResearchError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code = code
        self.details = details

    def payload(self):
        return {"ok": False, "error": {"code": self.code, "message": str(self), **self.details}}
