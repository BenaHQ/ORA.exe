"""Lumen Studio."""

# Certificati HTTPS dal sistema operativo (archivio di Windows) invece che dalla lista inclusa in Python:
# antivirus e proxy aziendali che ispezionano HTTPS aggiungono lì la loro autorità, e senza questo ogni
# richiesta (Hugging Face, GitHub, ricerca web) fallirebbe con CERTIFICATE_VERIFY_FAILED.
try:
    import truststore

    truststore.inject_into_ssl()
except Exception:  # noqa: BLE001 - senza truststore restano i certificati di Python
    pass
