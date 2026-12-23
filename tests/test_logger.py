"""
Tests for hsync_server.logger module.

Tests the loguru-based logging configuration.
"""

import logging

import pytest

from hsync_server import config
from hsync_server.config import VALID_LOG_FORMATS, VALID_LOG_LEVELS
from hsync_server.logger import (
    InterceptHandler,
    get_log_format,
    get_request_id,
    set_request_id,
    setup_logging,
)


class TestLogConstants:
    """Tests for logging constants."""

    def test_valid_log_levels(self):
        """Test all expected log levels are defined."""
        expected = ("debug", "info", "warning", "error", "critical")
        assert expected == VALID_LOG_LEVELS

    def test_valid_log_formats(self):
        """Test valid log formats."""
        assert VALID_LOG_FORMATS == ("text", "json")


class TestRequestIdContext:
    """Tests for request ID context functions."""

    def test_get_request_id_default_none(self):
        """Test get_request_id returns None by default."""
        set_request_id(None)
        assert get_request_id() is None

    def test_set_and_get_request_id(self):
        """Test setting and getting request ID."""
        set_request_id("test-request-123")
        assert get_request_id() == "test-request-123"
        set_request_id(None)  # cleanup

    def test_request_id_can_be_cleared(self):
        """Test request ID can be cleared."""
        set_request_id("test-id")
        set_request_id(None)
        assert get_request_id() is None


class TestInterceptHandler:
    """Tests for InterceptHandler class."""

    def test_handler_is_logging_handler(self):
        """Test InterceptHandler is a logging.Handler."""
        handler = InterceptHandler()
        assert isinstance(handler, logging.Handler)


class TestTimestampFormatter:
    """Tests for the timezone-aware timestamp formatter."""

    def _record(self):
        from datetime import UTC, datetime

        return {"time": datetime(2024, 1, 15, 10, 30, 45, 123000, tzinfo=UTC)}

    def test_utc_suffix(self):
        from zoneinfo import ZoneInfo

        from hsync_server.logger import _make_timestamp_formatter

        fmt = _make_timestamp_formatter(ZoneInfo("UTC"))
        assert fmt(self._record()) == "2024-01-15T10:30:45.123Z"

    def test_local_offset(self):
        from zoneinfo import ZoneInfo

        from hsync_server.logger import _make_timestamp_formatter

        fmt = _make_timestamp_formatter(ZoneInfo("Europe/Rome"))
        assert fmt(self._record()) == "2024-01-15T11:30:45.123+01:00"


class TestGetLogFormat:
    """Tests for get_log_format function."""

    def test_default_is_text(self, monkeypatch):
        """Test default format is 'text'."""
        monkeypatch.delenv("HSYNC_LOG_FORMAT", raising=False)
        config.get_settings.cache_clear()
        try:
            assert get_log_format() == "text"
        finally:
            config.get_settings.cache_clear()

    def test_json_format_from_env(self, monkeypatch):
        """Test JSON format from environment variable."""
        monkeypatch.setenv("HSYNC_LOG_FORMAT", "json")
        config.get_settings.cache_clear()
        try:
            assert get_log_format() == "json"
        finally:
            config.get_settings.cache_clear()

    def test_invalid_format_defaults_to_text(self, monkeypatch):
        """Test invalid format defaults to 'text'."""
        monkeypatch.setenv("HSYNC_LOG_FORMAT", "invalid")
        config.get_settings.cache_clear()
        try:
            assert get_log_format() == "text"
        finally:
            config.get_settings.cache_clear()


class TestSetupLogging:
    """Tests for setup_logging function."""

    def test_returns_loguru_logger(self):
        """Test setup_logging returns loguru logger."""
        result = setup_logging()
        # Loguru logger has specific attributes
        assert hasattr(result, "info")
        assert hasattr(result, "debug")
        assert hasattr(result, "warning")
        assert hasattr(result, "error")
        assert hasattr(result, "bind")

    def test_accepts_level_parameter(self, capsys):
        """The level parameter filters records below the configured severity."""
        from hsync_server.logger import ColorMode

        log = setup_logging(level="warning", color=ColorMode.NEVER)
        log.info("filtered-info-marker")
        log.warning("visible-warning-marker")

        out = capsys.readouterr().out
        assert "filtered-info-marker" not in out
        assert "visible-warning-marker" in out

    def test_debug_level_emits_debug_records(self, capsys):
        from hsync_server.logger import ColorMode

        log = setup_logging(level="debug", color=ColorMode.NEVER)
        log.debug("visible-debug-marker")

        assert "visible-debug-marker" in capsys.readouterr().out

    def test_invalid_level_raises(self):
        """Test invalid level raises ValueError."""
        with pytest.raises(ValueError) as exc_info:
            setup_logging(level="invalid")
        assert "Invalid log level" in str(exc_info.value)

    def test_accepts_json_format(self, capsys):
        """JSON mode emits one parseable JSON object per record."""
        import json

        from hsync_server.logger import ColorMode

        log = setup_logging(level="info", log_format="json", color=ColorMode.NEVER)
        log.info("json-marker")

        line = capsys.readouterr().out.strip()
        payload = json.loads(line)
        assert payload["record"]["message"] == "json-marker"
        assert payload["text"].startswith("json-marker")

    def test_accepts_text_format(self, capsys):
        """Text mode emits the message as plain text, not JSON."""
        from hsync_server.logger import ColorMode

        log = setup_logging(level="info", log_format="text", color=ColorMode.NEVER)
        log.info("text-marker")

        out = capsys.readouterr().out
        assert "text-marker" in out
        assert not out.lstrip().startswith("{")

    def test_uvicorn_loggers_configured(self):
        """Test uvicorn loggers are configured."""
        setup_logging()

        uvicorn_error = logging.getLogger("uvicorn.error")
        uvicorn_access = logging.getLogger("uvicorn.access")

        assert uvicorn_error.propagate is False
        assert uvicorn_access.propagate is False
        assert len(uvicorn_error.handlers) >= 1
        assert len(uvicorn_access.handlers) >= 1

    def test_hsync_logger_also_configured(self):
        """Test 'hsync' logger is also configured for backward compatibility."""
        setup_logging()
        hsync_logger = logging.getLogger("hsync")
        assert hsync_logger.propagate is False
        assert len(hsync_logger.handlers) >= 1
