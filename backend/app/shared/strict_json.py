def finite_json(_):
    raise ValueError("Неконечное число")


def object_fields(entries):
    fields = dict(entries)
    if len(fields) != len(entries):
        raise ValueError("Повторяющиеся поля")
    return fields
