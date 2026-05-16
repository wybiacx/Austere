from core.tools.calculator import calculator


class TestCalculator:
    def test_basic_math(self):
        assert calculator("2 + 3 * 4") == "14"

    def test_math_module(self):
        assert calculator("math.sqrt(16)") == "4.0"

    def test_range_limit(self):
        result = calculator("sum(range(100001))")
        assert "range exceeds limit" in result

    def test_power_limit(self):
        result = calculator("2 ** 1001")
        assert "power exponent exceeds limit" in result

    def test_rejects_unsafe_syntax(self):
        result = calculator("__import__('os').system('echo bad')")
        assert result.startswith("Error evaluating expression")
