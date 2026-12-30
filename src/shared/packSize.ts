import type { Product } from '../types.js';
import { num } from './format.js';

// weight_g хранит граммы либо миллилитры. Категория товара единицу не определяет.
const SIZE = /(\d{1,3}[ \u00a0\u202f]\d{3}|\d+(?:[.,]\d+)?)\s*(кг|kg|гр|миллилитр(?:а|ов)?|мл|ml|литр(?:а|ов)?|г|g|л|l)(?![а-яёa-z])/giu;
const BEFORE = /\d+\s*(?:(?:шт|уп|пач)\.?\s*(?:[xх×*]\s*)?|[xх×*]\s*)(?:по\s*)?$/iu;
const AFTER = /^\s*(?:[xх×*]\s*\d+|\d+\s*(?:шт|уп|пач)(?![а-яёa-z]))/iu;

export function hasPackSize(name: string): boolean {
  return !name.matchAll(SIZE).next().done;
}

function* measures(names: (string | null | undefined)[]) {
  for (const name of names) {
    if (!name) continue;
    for (const match of name.matchAll(SIZE)) {
      const [token, value, unit] = match;
      const amount = Number(value.replace(/\s/g, '').replace(',', '.')) * (/^[лlкk]/iu.test(unit) ? 1000 : 1);
      const at = match.index!;
      const multiple = BEFORE.test(name.slice(0, at)) || AFTER.test(name.slice(at + token.length));
      yield {amount, mass: /^[кkгg]/iu.test(unit), multiple};
    }
  }
}

export function volumeOnly(size: number | null, ...names: (string | null | undefined)[]): boolean {
  let volume = false;
  for (const measure of measures(names)) {
    if (measure.mass) {
      if (size == null || (!measure.multiple && Math.abs(measure.amount - size) <= 1e-6)) return false;
    } else {
      volume = true;
    }
  }
  return volume;
}

/** Для сравнения фасовок оставляем массы в граммах, например 800 г вместо 1000 г. */
export function comparisonSize(size: number | null, ...names: (string | null | undefined)[]): string | null {
  if (!size || !Number.isFinite(size) || size <= 0) return null;
  let volume = false;
  let mass = false;
  for (const measure of measures(names)) {
    if (measure.mass) {
      mass = true;
      continue;
    }
    volume = true;
    if (measure.multiple || Math.abs(measure.amount - size) > 1e-6) return null;
  }
  if (volume && mass) return null;
  if (volume) return size >= 1000 ? num(size / 1000, 6) + ' л' : num(size) + ' мл';
  return num(size) + ' г';
}

export function packLabel(size: number | null, ...names: (string | null | undefined)[]): string | null {
  const label = comparisonSize(size, ...names);
  return size && size >= 1000 && label?.endsWith(' г') ? num(size / 1000, 6) + ' кг' : label;
}

export function nameWithPack(
  name: string, unit: string, size: number | null, ...sources: (string | null | undefined)[]
): string {
  const title = name.trim();
  const label = unit === 'pcs' && !hasPackSize(title) ? packLabel(size, ...sources) : null;
  return label ? title + ' ' + label : title;
}

export function productSize(p: Pick<Product, 'unit' | 'weight_g' | 'name' | 'title'>, offerName?: string | null): string {
  if (p.unit === 'kg') return 'на вес';
  return packLabel(p.weight_g, p.name, p.title, offerName) || 'шт';
}

export function packSuffix(size: number, name?: string | null): string {
  const label = packLabel(size, name);
  return label ? ' /уп. ' + label : ' /уп.';
}
