/* Cartão do registro de medicamento (consultar_status_medicamento). Tudo o que aparece veio no resultado da ferramenta. */
var FRASE_FONTE = 'Confira sempre na fonte oficial da Anvisa (portal de consultas) antes de usar.';
var LIMITE_CARTOES = 25;
var raiz = document.getElementById('raiz');

/** A situação como a fonte entrega: 'Ativo' ou 'Inativo'. Qualquer outro texto (os dados de exemplo trazem 'válido') fica neutro. */
function selo(r, exemplo) {
  var bruto = (r.situacao || '').trim();
  var s = bruto.toLowerCase();
  // Registro que saiu da última publicação: o que a base guarda é a situação antiga, então nada de verde.
  if (!exemplo && r.visto_na_ultima_coleta === false && (s === 'ativo' || s === 'inativo')) {
    return el('span', 'selo aviso', bruto + ' (não confirmado)');
  }
  if (!exemplo && s === 'ativo') return el('span', 'selo ok', 'Ativo');
  if (!exemplo && s === 'inativo') return el('span', 'selo ruim', 'Inativo');
  return el('span', 'selo neutro', bruto || 'Situação não informada');
}

function cartao(r, exemplo, hoje) {
  var c = el('article', 'item');
  c.dataset.testid = 'registro';
  var l1 = el('div', 'linha1');
  l1.append(el('div', 'nome', r.nome_produto), selo(r, exemplo));
  c.append(l1);
  var vencido = r.data_situacao && r.data_situacao < hoje;
  var campos = el('div', 'campos');
  [campo('Registro nº', r.numero_registro),
   campo('Validade do registro', r.data_situacao ? dataBR(r.data_situacao) : null),
   campo('Titular', r.empresa_detentora),
   campo('Princípio ativo', r.principio_ativo),
   campo('Categoria', r.categoria)].forEach(function (n) { if (n) campos.append(n); });
  c.append(campos);
  if (vencido) { var v = el('span', 'chip ruim', 'Data de validade vencida'); v.dataset.testid = 'vencida'; c.append(v); }
  if (r.visto_na_ultima_coleta === false) c.append(el('span', 'chip aviso', 'Não apareceu na última publicação da Anvisa: a situação pode estar desatualizada'));
  return c;
}

/** Um pedido para a busca inteira: o cartão de cada registro já mostra tudo o que a base tem dele. */
function pedidoDeResumo(termo) {
  if (!/^[\p{L}\d][\p{L}\d .,+-]{1,59}$/u.test(termo || '')) return '';
  return 'Resuma os registros de "' + termo + '" na Anvisa: quantos estão ativos, de quais empresas e quais vencem primeiro, dizendo o que a base não permite afirmar.';
}

function desenhar(d) {
  raiz.replaceChildren();
  if (!d) { raiz.append(cabecalho('Registro de medicamento'), el('div', 'vazio', 'Sem dados para mostrar.')); return; }
  if (d.recado) { raiz.append(cabecalho('Registro de medicamento na Anvisa'), recado(d.recado)); return; }
  var lista = d.resultados || [];
  var exemplo = d.fonte === 'mock';
  var sub = el('span', 'sub', d.termo_consultado ? 'Busca: ' + d.termo_consultado : '');
  var cab = cabecalho('Registro de medicamento na Anvisa');
  cab.append(sub);
  raiz.append(cab);
  if (exemplo) raiz.append(faixa('Dados de exemplo: não são registro real da Anvisa. Não use como informação regulatória.', 'aviso'));
  if (d.aviso) raiz.append(faixa(avisoParaPessoa(d.aviso, Math.min(lista.length, LIMITE_CARTOES)), 'aviso'));
  var corpo = el('div', 'corpo');
  if (!lista.length) corpo.append(el('div', 'vazio', 'Nenhum registro casa com este termo.'));
  var hoje = hojeISO();
  emPartes(corpo, lista.slice(0, LIMITE_CARTOES), function (r) { return cartao(r, exemplo, hoje); });
  raiz.append(corpo);
  var pedido = lista.length && !exemplo ? resumir(pedidoDeResumo(d.termo_consultado)) : null;
  if (pedido) raiz.append(pedido);
  var pe = el('div', 'pe');
  pe.append(el('div', 'fonte', FRASE_FONTE));
  var n = typeof d.total === 'number' ? d.total : lista.length;
  var qtd = 'O cartão traz ' + Math.min(lista.length, LIMITE_CARTOES) + ' de ' + n + ' registros que casam com o termo.';
  if (lista.length > LIMITE_CARTOES) qtd += ' O texto da resposta traz todos os ' + lista.length + ' retornados.';
  else if (d.truncado) qtd += ' Os demais existem e não estão aqui.';
  pe.append(el('div', '', qtd));
  if (d.coletado_em) pe.append(el('div', '', 'Base atualizada em ' + dataHoraBR(d.coletado_em) + '.'));
  raiz.append(pe);
}

Ponte.iniciar({
  nome: 'anvisa-mcp-registro',
  aoResultado: desenhar,
  aoCancelar: function () { raiz.replaceChildren(cabecalho('Registro de medicamento na Anvisa'), el('div', 'vazio', 'A consulta foi cancelada.')); },
  aoSemHost: function () { if (!raiz.firstChild) desenhar(null); }
});
raiz.append(cabecalho('Registro de medicamento na Anvisa'), el('div', 'vazio', 'Consultando...'));
