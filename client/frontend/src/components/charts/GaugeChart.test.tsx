import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { GaugeChart } from './GaugeChart';

describe('GaugeChart', () => {
  it('renders label, value and unit', () => {
    render(
      <GaugeChart
        value={23.5}
        min={-20}
        max={60}
        unit="°C"
        label="Temperatura"
      />,
    );

    expect(screen.getByText('Temperatura')).toBeInTheDocument();
    expect(screen.getByText(/23\.5/)).toBeInTheDocument();
  });

  it('renders placeholder when value is null', () => {
    render(
      <GaugeChart
        value={null}
        min={-20}
        max={60}
        unit="°C"
        label="Temperatura"
      />,
    );

    expect(screen.getByText('—')).toBeInTheDocument();
  });
});
