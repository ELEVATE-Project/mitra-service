"""
Custom model field types shared across chatbot models.

Kept in their own module (and not inside a model file) because migrations
import a field class by its full dotted path, e.g.
``chatbot.models.fields.LowercaseCharField``. Moving or renaming this class
later would break existing migrations, so keep the path stable.
"""

from django.db import models


class LowercaseCharField(models.CharField):
    """
    A CharField that always stores its value trimmed and in lower case.

    Example: ``"SAATHI"``, ``" Saathi "`` and ``"saathi"`` are all stored as
    ``"saathi"``.

    Why a field type instead of overriding ``Model.save()``:
    ``save()`` is skipped by ``QuerySet.update()`` and ``bulk_create()``.
    The hooks below run on every write path Django has, so the stored value
    is lower case no matter how the row is written. They also run on lookups,
    so ``filter(field="SAATHI")`` matches the stored ``"saathi"``.

    Empty values (``None``, ``""`` or only spaces) are replaced with the
    field's default when saving, so the column never holds a blank value.
    For that reason, give this field a ``default``.
    """

    def get_prep_value(self, value):
        # Called for both saves and lookups: normalise the text here.
        value = super().get_prep_value(value)
        if isinstance(value, str):
            value = value.strip().lower()
        return value

    def get_db_prep_save(self, value, connection):
        # Called only when writing (save, update, bulk_create), not on lookups.
        # Swap empty input for the default before the value is lower-cased
        # and sent to the database.
        if value is None or (isinstance(value, str) and not value.strip()):
            value = self.get_default()
        return super().get_db_prep_save(value, connection)
