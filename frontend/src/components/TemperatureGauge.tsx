import React, { useId } from 'react';

interface TemperatureGaugeProps {
  value: number;
  label: string;
  compact?: boolean;
}

export const TemperatureGauge: React.FC<TemperatureGaugeProps> = ({ value, label, compact = false }) => {
  const clamped = Math.max(0, Math.min(100, Number(value || 0)));
  const angleDeg = -135 + (clamped / 100) * 270;
  const rad = ((angleDeg - 90) * Math.PI) / 180;
  const cx = 90;
  const cy = 92;
  const needleLen = 54;
  const nx = cx + needleLen * Math.cos(rad);
  const ny = cy + needleLen * Math.sin(rad);

  const rawId = useId();
  const gradId = `gaugeGrad_${rawId.replace(/[^a-zA-Z0-9_-]/g, '')}`;
  const valColor = clamped < 35 ? '#10b981' : clamped < 68 ? '#f59e0b' : '#ef4444';

  const svgW = compact ? 132 : 176;
  const svgH = compact ? 104 : 138;

  return (
    <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', minWidth: compact ? 128 : 170 }}>
      <svg viewBox="0 0 180 142" width={svgW} height={svgH}>
        <defs>
          <linearGradient id={gradId} x1="0%" y1="100%" x2="100%" y2="0%">
            <stop offset="0%" stopColor="#10b981" />
            <stop offset="50%" stopColor="#f59e0b" />
            <stop offset="100%" stopColor="#ef4444" />
          </linearGradient>
        </defs>
        <path
          d="M 38 134 A 66 66 0 1 1 142 134"
          fill="none"
          stroke="#1e293b"
          strokeWidth="12"
          strokeLinecap="round"
        />
        <path
          d="M 38 134 A 66 66 0 1 1 142 134"
          fill="none"
          stroke={`url(#${gradId})`}
          strokeWidth="12"
          strokeLinecap="round"
        />
        <text x="24" y="138" fontSize="9" fill="#64748b">0</text>
        <text x="16" y="76" fontSize="9" fill="#64748b">20</text>
        <text x="84" y="18" fontSize="9" fill="#64748b">50</text>
        <text x="150" y="76" fontSize="9" fill="#64748b">80</text>
        <text x="144" y="138" fontSize="9" fill="#64748b">100</text>
        <line x1={cx} y1={cy} x2={nx} y2={ny} stroke="#f8fafc" strokeWidth="3" strokeLinecap="round" />
        <circle cx={cx} cy={cy} r="5" fill="#f8fafc" />
        <text x={cx} y="124" textAnchor="middle" fontSize="22" fontWeight="700" fill={valColor}>
          {clamped.toFixed(1)}
          <tspan fontSize="11" fill="#94a3b8">°C</tspan>
        </text>
      </svg>
      <div style={{ fontSize: compact ? 11.5 : 12.5, fontWeight: 600, color: '#cbd5e1', marginTop: -4 }}>{label}</div>
    </div>
  );
};
