"""Backup for a manually selected primary pass."""


def run(session):
    return session.repeat_primary()
