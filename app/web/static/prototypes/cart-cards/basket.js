const products = [
  {photo:'yoghurt', title:'Биойогурт «Актибио» с персиком и малиной без сахара, 3%, 130 г', qty:2, unit:53, group:'Магнит'},
  {photo:'biolact', title:'Биолакт «Тёма», клубника и банан, 3%, 206 г', qty:2, unit:46, group:'Магнит'},
  {photo:'oats', title:'Овсяные хлопья «Ясно солнышко» № 2, 500 г', qty:1, unit:97, group:'Магнит'},
  {photo:'water', title:'Вода «Легенда гор Архыз» негазированная, 5 л', qty:1, unit:133, group:'Лента'},
  {photo:'eggs', title:'Яйцо «Окское» белое, С1, 10 шт.', qty:1, unit:0, group:'Нет в этом варианте'}
];
const missing = 'Нет в этом варианте';
const money = value => new Intl.NumberFormat('ru-RU').format(value) + ' ₽';
const total = rows => rows.reduce((sum, p) => sum + p.qty * p.unit, 0);
function productRow(p) {
  return `<article class="row"><img alt="" src="${p.photo}.webp"><div class="title">${p.title}</div>
    <div class="price">${p.group === missing ? 'Нет в наличии' : money(p.unit * p.qty)}</div>
    <div class="controls"><button data-product="${p.photo}" data-step="-1" aria-label="Убавить: ${p.title}"><span>−</span></button>
    <span class="quantity" aria-label="Количество">${p.qty}</span>
    <button data-product="${p.photo}" data-step="1" aria-label="Добавить: ${p.title}"><span>+</span></button></div></article>`;
}
function groupRows(group) {
  const rows = products.filter(p => p.group === group && p.qty > 0);
  if (!rows.length) return '';
  const absent = group === missing;
  const mark = group === 'Магнит' ? '<span class="mark">М</span>' : '<span class="mark blue">Л</span>';
  return `<section class="shop ${absent ? 'missing' : ''}"><div class="subtotal">
    ${absent ? '' : mark}<b>${group}</b>${absent ? '' : '<strong>'+money(total(rows))+'</strong>'}</div>
    ${rows.map(productRow).join('')}</section>`;
}
function basketLayout(layout) {
  const count = products.filter(p => p.qty > 0).length;
  const noun = count === 1 ? 'товар' : count >= 2 && count <= 4 ? 'товара' : 'товаров';
  return `<main class="${layout}"><header><button class="basket" data-details aria-haspopup="dialog">Корзина <small>⌄</small></button>
    <div class="count">${count} ${noun}</div></header>
    ${['Магнит','Лента',missing].map(groupRows).join('')}
    <div class="foot"><span>Товары в наличии</span><strong>${money(total(products))}</strong></div></main>`;
}
document.addEventListener('click', event => {
  if (event.target.closest('[data-details]')) return document.getElementById('details').showModal();
  const button = event.target.closest('button[data-step]');
  if (!button) return;
  const p = products.find(p => p.photo === button.dataset.product);
  p.qty = Math.max(0, p.qty + Number(button.dataset.step));
  stage.innerHTML = variants[current]();
  const next = stage.querySelector('[data-product="'+p.photo+'"][data-step="'+button.dataset.step+'"]');
  (next || stage.querySelector('[data-details]')).focus({preventScroll:true});
});
const variants = [compactRows, underRows, topnameRows];
