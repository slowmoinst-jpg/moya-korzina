import React from 'react';
import { NNBSP, rub, wholeText } from '../../src/shared/format';
import { ChainMark, Icon, MoneyWhole } from './Icons';
import {
  pluralGoodsGenitive,
  pluralOrders,
  STORE_COLOR,
  type VariantOptionModel,
} from '../utils/unifiedBasket';

export const CoverageRing: React.FC<{
  have: number;
  total: number;
  size?: number;
}> = ({ have, total, size = 44 }) => {
  const safeTotal = Math.max(1, total);
  const pct = Math.min(1, Math.max(0, have / safeTotal));
  const r = 18.5;
  const c = 2 * Math.PI * r;
  const isFull = have >= total && total > 0;
  return (
    <span
      className="ub-ring"
      style={{ width: size, height: size }}
      aria-label={`${have} из ${total}`}
    >
      <svg viewBox="0 0 44 44" aria-hidden="true">
        <circle className="ub-ring-bg" cx="22" cy="22" r={r} />
        <circle
          className={`ub-ring-fg ${isFull ? 'is-ok' : 'is-warn'}`}
          cx="22"
          cy="22"
          r={r}
          strokeDasharray={c}
          strokeDashoffset={c * (1 - pct)}
        />
      </svg>
      <span className="ub-ring-txt num">
        {have}/{total}
      </span>
    </span>
  );
};

export const MissingIcon: React.FC<{ className?: string }> = ({ className = 'ub-miss-ic' }) => (
  <svg
    className={className}
    viewBox="0 0 20 20"
    fill="none"
    stroke="currentColor"
    strokeWidth="1.9"
    strokeLinecap="round"
    aria-hidden="true"
  >
    <circle cx="10" cy="10" r="8" />
    <path d="M6.4 10h7.2" />
  </svg>
);

interface VariantListPanelProps {
  options: VariantOptionModel[];
  hasAnyBonuses: boolean;
  applyBonuses: boolean;
  onToggleApplyBonuses?: (next: boolean) => void;
  onSelect: (index: number) => void;
  onAfterSelect?: () => void;
}

export const VariantListPanel: React.FC<VariantListPanelProps> = ({
  options,
  hasAnyBonuses,
  applyBonuses,
  onToggleApplyBonuses,
  onSelect,
  onAfterSelect,
}) => {
  if (!options.length) return null;

  const deliverable = options.filter((o) => o.minOrderShortfall === 0);
  const belowMin = options.filter((o) => o.minOrderShortfall > 0);
  const maxPrice = Math.max(...options.map((o) => o.total), 1);

  const renderRow = (opt: VariantOptionModel) => {
    const priceRatio = Math.max(32, Math.min(100, Math.round((opt.total / maxPrice) * 100)));
    const fewerThanBest = opt.lack > opt.bestLack;
    const diffClass = opt.isBest
      ? ' is-best-lbl'
      : opt.minOrderShortfall > 0 || fewerThanBest
        ? ' is-warn'
        : opt.diffFromBest < 0
          ? ' is-ok'
          : '';
    const diffText = opt.isBest
      ? 'Лучший'
      : opt.minOrderShortfall > 0
        ? `+${wholeText(opt.minOrderShortfall)} до мин.`
        : fewerThanBest
          ? `нет ${pluralGoodsGenitive(opt.lack)}`
          : opt.diffFromBest < 0
            ? `−${wholeText(Math.abs(opt.diffFromBest))}`
            : opt.diffFromBest > 0
              ? `+${wholeText(opt.diffFromBest)}`
              : 'так же';

    return (
      <button
        key={opt.key}
        type="button"
        className={`ub-vrow${opt.isSelected ? ' is-selected' : ''}${opt.isBest ? ' is-best' : ''}${opt.minOrderShortfall > 0 ? ' is-below-min' : ''}`}
        aria-pressed={opt.isSelected}
        onClick={() => {
          onSelect(opt.index);
          onAfterSelect?.();
        }}
      >
        <div className="ub-vrow-top">
          <div className="ub-vrow-left">
            <span className="ub-mark-stack">
              {opt.codes.map((c) => (
                <ChainMark key={c} code={c} />
              ))}
            </span>
            <div className="ub-vrow-name-wrap">
              <div className="ub-vrow-title">{opt.title}</div>
              <div className="ub-vrow-why">{opt.why}</div>
            </div>
          </div>

          <div className="ub-vrow-right">
            <CoverageRing have={opt.have} total={opt.of} size={40} />
            <div className="ub-vrow-price-col">
              <span className="ub-vrow-price num">
                <MoneyWhole value={opt.total} />
              </span>
              <span className={`ub-vrow-diff num${diffClass}`}>{diffText}</span>
            </div>
          </div>
        </div>

        <div className="ub-vrow-bars" aria-hidden="true">
          <div className="ub-vrow-pricebar">
            <div className="ub-vrow-pricebar-fill" style={{ width: `${priceRatio}%` }}>
              {opt.segments.map((seg) => (
                <span
                  key={seg.code}
                  style={{
                    width: `${seg.pct}%`,
                    background: STORE_COLOR[seg.code] || 'var(--ink)',
                  }}
                />
              ))}
            </div>
          </div>
        </div>

        <div className="ub-vrow-meta num">
          <span>{pluralOrders(opt.storeCount)}</span>
          <span aria-hidden="true">·</span>
          <span>доставка {opt.delivery > 0 ? wholeText(opt.delivery) : `0${NNBSP}₽`}</span>
          {opt.savingsTotal > 0 && (
            <>
              <span aria-hidden="true">·</span>
              <span className="ub-vrow-meta-ok">скидка −{wholeText(opt.savingsTotal)}</span>
            </>
          )}
          {opt.cashback > 0 && (
            <>
              <span aria-hidden="true">·</span>
              <span className="ub-vrow-meta-ok">кэшбэк +{wholeText(opt.cashback)}</span>
            </>
          )}
          {opt.liveVerified && (
            <>
              <span aria-hidden="true">·</span>
              <span className="ub-vrow-meta-ok">живые цены</span>
            </>
          )}
        </div>
      </button>
    );
  };

  return (
    <>
      {hasAnyBonuses && onToggleApplyBonuses && (
        <button
          type="button"
          className={`ub-bonus-inline${applyBonuses ? ' is-on' : ''}`}
          role="switch"
          aria-checked={applyBonuses}
          onClick={() => onToggleApplyBonuses(!applyBonuses)}
        >
          <span>Списывать бонусы магазинов</span>
          <span className={`spa-switch${applyBonuses ? ' on' : ''}`} aria-hidden="true">
            <i />
          </span>
        </button>
      )}

      <div className="ub-picker-list">
        {deliverable.map(renderRow)}
        {belowMin.length > 0 && (
          <>
            <div className="ub-picker-sep">
              Нужно добавить до минимальной суммы · {belowMin.length}
            </div>
            {belowMin.map(renderRow)}
          </>
        )}
      </div>
    </>
  );
};

interface VariantPickerDropdownProps {
  open: boolean;
  options: VariantOptionModel[];
  hasAnyBonuses: boolean;
  applyBonuses: boolean;
  onToggleApplyBonuses?: (next: boolean) => void;
  onSelect: (index: number) => void;
  onClose: () => void;
}

export const VariantPickerDropdown: React.FC<VariantPickerDropdownProps> = ({
  open,
  options,
  hasAnyBonuses,
  applyBonuses,
  onToggleApplyBonuses,
  onSelect,
  onClose,
}) => {
  if (!open || !options.length) return null;

  return (
    <div className="ub-picker-backdrop" onClick={onClose}>
      <div
        className="ub-picker-panel"
        role="dialog"
        aria-modal="true"
        aria-label="Варианты заказа"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="ub-picker-head">
          <div>
            <div className="ub-picker-title">Варианты заказа · {options.length}</div>
            <div className="ub-picker-sub">Цена, наличие, доставка, скидки и кэшбэк</div>
          </div>
          <button
            type="button"
            className="ub-icon-btn"
            aria-label="Свернуть варианты"
            onClick={onClose}
          >
            <Icon name="x" className="i ub-i-sm" />
          </button>
        </div>

        <VariantListPanel
          options={options}
          hasAnyBonuses={hasAnyBonuses}
          applyBonuses={applyBonuses}
          onToggleApplyBonuses={onToggleApplyBonuses}
          onSelect={onSelect}
          onAfterSelect={onClose}
        />
      </div>
    </div>
  );
};

export function formatExactOrWhole(amount: number): string {
  return Number.isInteger(amount) ? wholeText(amount) : rub(amount);
}
