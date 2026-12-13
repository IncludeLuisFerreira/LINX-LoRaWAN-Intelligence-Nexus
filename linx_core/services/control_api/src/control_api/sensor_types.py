"""Catálogo de templates de ``sensor_type`` (#409).

Um template descreve, para cada tipo de sensor, o conjunto de campos que o
dashboard deve renderizar e como (unidade, tipo de gráfico, agregação e escala
do gauge). É código, não banco: a edição manual futura mexe nas linhas de
``telemetry_field`` materializadas no provisionamento, não aqui.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class FieldDef:
    field_name: str
    label: str | None = None
    unit: str | None = None
    chart_type: str = "line"
    aggregation: str = "none"
    min: float | None = None
    max: float | None = None
    sort_order: int = 0


@dataclass(frozen=True)
class SensorTypeTemplate:
    label: str
    fields: list[FieldDef]


SENSOR_TYPE_TEMPLATES: dict[str, SensorTypeTemplate] = {
    "temperature": SensorTypeTemplate(
        label="Temperatura",
        fields=[
            FieldDef(
                field_name="temperature",
                label="Temperatura",
                unit="°C",
                chart_type="gauge",
                min=-20.0,
                max=60.0,
                sort_order=0,
            ),
            FieldDef(
                field_name="battery",
                label="Bateria",
                unit="%",
                chart_type="number",
                min=0.0,
                max=100.0,
                sort_order=1,
            ),
        ],
    ),
    "humidity": SensorTypeTemplate(
        label="Umidade",
        fields=[
            FieldDef(
                field_name="humidity",
                label="Umidade",
                unit="%",
                chart_type="gauge",
                min=0.0,
                max=100.0,
                sort_order=0,
            ),
            FieldDef(
                field_name="battery",
                label="Bateria",
                unit="%",
                chart_type="number",
                min=0.0,
                max=100.0,
                sort_order=1,
            ),
        ],
    ),
    "weather": SensorTypeTemplate(
        label="Estação meteorológica",
        fields=[
            FieldDef(
                field_name="temperature",
                label="Temperatura",
                unit="°C",
                chart_type="gauge",
                min=-20.0,
                max=60.0,
                sort_order=0,
            ),
            FieldDef(
                field_name="humidity",
                label="Umidade",
                unit="%",
                chart_type="gauge",
                min=0.0,
                max=100.0,
                sort_order=1,
            ),
            FieldDef(
                field_name="pressure",
                label="Pressão",
                unit="hPa",
                chart_type="number",
                sort_order=2,
            ),
        ],
    ),
    "generic": SensorTypeTemplate(label="Genérico", fields=[]),
}


def resolve_sensor_type(sensor_type: str) -> SensorTypeTemplate | None:
    return SENSOR_TYPE_TEMPLATES.get(sensor_type)


def sensor_type_catalog() -> list[dict]:
    """Catálogo serializado para `GET /api/v1/sensor-types`."""
    return [
        {
            "id": sensor_type,
            "label": template.label,
            "fields": [
                {
                    "field_name": field.field_name,
                    "label": field.label,
                    "unit": field.unit,
                    "chart_type": field.chart_type,
                    "aggregation": field.aggregation,
                    "min": field.min,
                    "max": field.max,
                }
                for field in template.fields
            ],
        }
        for sensor_type, template in SENSOR_TYPE_TEMPLATES.items()
    ]
