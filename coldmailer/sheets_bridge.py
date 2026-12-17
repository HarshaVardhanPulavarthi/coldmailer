from __future__ import annotations

from typing import Any

import requests


class BridgeError(RuntimeError):
    """Raised when communicating with the Google Apps Script bridge fails."""


class SheetsBridgeClient:
    def __init__(self, bridge_url: str, bridge_secret: str, timeout: int = 60) -> None:
        if not bridge_url or "script.google.com" not in bridge_url:
            raise BridgeError(
                "Invalid or missing bridge_url in config.yaml. Deploy apps_script/Code.gs as a Web App first."
            )
        if not bridge_secret or bridge_secret == "CHANGE_ME_TO_A_RANDOM_SECRET":
            raise BridgeError("Please set a real bridge_secret in config.yaml and Apps Script.")
        self.bridge_url = bridge_url
        self.bridge_secret = bridge_secret
        self.timeout = timeout
        self.session = requests.Session()

    def _post(self, action: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = dict(payload or {})
        body["action"] = action
        body["secret"] = self.bridge_secret
        try:
            resp = self.session.post(
                self.bridge_url,
                json=body,
                timeout=self.timeout,
                allow_redirects=True,
            )
            resp.raise_for_status()
        except requests.RequestException as exc:
            raise BridgeError(f"Bridge HTTP request failed ({action}): {exc}") from exc

        try:
            data = resp.json()
        except ValueError as exc:
            raise BridgeError(
                f"Bridge did not return JSON ({action}). Check Apps Script deployment access ('Anyone'): {resp.text[:300]}"
            ) from exc

        if not data.get("ok"):
            raise BridgeError(f"Bridge returned error ({action}): {data.get('error')}")
        return data

    def health(self) -> dict[str, Any]:
        try:
            resp = self.session.get(
                self.bridge_url,
                params={"action": "health", "secret": self.bridge_secret},
                timeout=self.timeout,
                allow_redirects=True,
            )
            resp.raise_for_status()
            data = resp.json()
        except Exception as exc:
            raise BridgeError(f"Bridge health check failed: {exc}") from exc
        if not data.get("ok"):
            raise BridgeError(f"Bridge health check error: {data.get('error')}")
        return data

    def get_rows(self) -> list[dict[str, Any]]:
        data = self._post("get_rows")
        return list(data.get("rows") or [])

    def update_row(self, row_index: int, fields: dict[str, Any]) -> dict[str, Any]:
        return self._post("update_row", {"rowIndex": row_index, "fields": fields})

    def send_initial(
        self,
        *,
        row_index: int,
        to: str,
        subject: str,
        body: str,
        html_body: str = "",
        sender_name: str,
        attachment_name: str,
        attachment_base64: str,
        sheet_fields: dict[str, Any],
    ) -> dict[str, Any]:
        return self._post(
            "send_initial",
            {
                "rowIndex": row_index,
                "to": to,
                "subject": subject,
                "body": body,
                "htmlBody": html_body,
                "senderName": sender_name,
                "attachmentName": attachment_name,
                "attachmentBase64": attachment_base64,
                "sheetFields": sheet_fields,
            },
        )

    def send_followup(
        self,
        *,
        row_index: int,
        to: str,
        subject: str,
        body: str,
        html_body: str = "",
        sender_name: str,
        thread_id: str,
        message_id: str,
        followup_count: int,
        attachment_name: str = "",
        attachment_base64: str = "",
        sheet_fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._post(
            "send_followup",
            {
                "rowIndex": row_index,
                "to": to,
                "subject": subject,
                "body": body,
                "htmlBody": html_body,
                "senderName": sender_name,
                "threadId": thread_id,
                "messageId": message_id,
                "followupCount": followup_count,
                "attachmentName": attachment_name,
                "attachmentBase64": attachment_base64,
                "sheetFields": sheet_fields or {},
            },
        )
