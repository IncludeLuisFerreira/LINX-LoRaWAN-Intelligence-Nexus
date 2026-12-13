import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { NumberCard } from './NumberCard';

describe('NumberCard', () => {
  it('renders label and value', () => {
    render(<NumberCard value={45} unit="%" label="Umidade" />);

    expect(screen.getByText('Umidade')).toBeInTheDocument();
    expect(screen.getByText(/45/)).toBeInTheDocument();
  });

  it('renders placeholder when value is null', () => {
    render(<NumberCard value={null} unit="%" label="Umidade" />);

    expect(screen.getByText('—')).toBeInTheDocument();
  });
});
