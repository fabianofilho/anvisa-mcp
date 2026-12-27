/* Lista de SaMD recentes (buscar_samd_recentes). O veredito de IA é heurístico: o cartão diz isso em cada item. */
var FRASE_FONTE = 'Confira sempre na fonte oficial da Anvisa (portal de consultas) antes de usar. O veredito sobre IA é heurístico, feito por um modelo lendo o texto do registro: a Anvisa não publica esse campo.';
var LIMITE_ITENS = 40;
var raiz = document.getElementById('raiz');

/** usa_ia None, origem nao_classificado ou indisponivel é "não se sabe", nunca "sem IA". */
function classificado(c) {
  return !!c && c.usa_ia !== null && c.usa_ia !== undefined && c.origem !== 'nao_classificado' && c.origem !== 'indisponivel';
}
function veredito(c) {
  if (!classificado(c)) return el('span', 'selo neutro', 'Não classificado');
  if (c.usa_ia === true) return el('span', 'selo aviso', 'Indício de IA (heurístico)');
  return el('span', 'selo neutro', 'Sem indício de IA (heurístico)');
}

/** O servidor soma no mesmo número o que não foi classificado e o que teve confiança baixa: a frase vale para os dois. */
function fraseIndeterminados(n) {
  return n + (n === 1 ? ' ficou' : ' ficaram') + ' de fora por falta de classificação ou por confiança baixa: isso não é o mesmo que não usar IA.';
}

function fraseVazia(d) {
  if (!d.analisados) return 'Nenhum registro analisado.';
  if (d.indeterminados === d.analisados) return 'O registro público da Anvisa não informa se o produto usa IA, e nenhum dos ' + d.analisados + ' analisados tem classificação confiável. Isso não significa que não usem.';
  return 'Nenhum dos registros analisados passou no filtro. Isso não prova que não existam: veja os números abaixo.';
}

function pedidoDeResumo(r) {
  if (!/^[\d./-]{3,20}$/.test(r.numero_registro || '')) return '';
  return 'Resuma o dispositivo médico de registro nº ' + r.numero_registro + ' na Anvisa, da lista acima: para que serve, a classe de risco e o que o registro diz ou não diz sobre uso de IA.';
}

function item(r, exemplo) {
  var c = el('article', 'item');
  c.dataset.testid = 'samd';
  var l1 = el('div', 'linha1');
  l1.append(el('div', 'nome', r.nome_produto), veredito(r.classificacao));
  c.append(l1);
  var campos = el('div', 'campos');
  var vigente = (r.situacao || '').toUpperCase() === 'VIGENTE';
  [campo('Registro nº', r.numero_registro),
   campo('Titular', r.empresa_detentora),
   campo('Classe de risco', r.classe_risco),
   campo('Registrado em', r.data_registro ? dataBR(r.data_registro) : null),
   campo('Situação na fonte', vigente ? 'VIGENTE' : (r.validade_registro ? 'Validade até ' + dataBR(r.validade_registro) : r.situacao))
  ].forEach(function (n) { if (n) campos.append(n); });
  c.append(campos);
  var k = r.classificacao;
  // Sem classificação, a justificativa é um recado do servidor, não do modelo.
  if (classificado(k) && k.justificativa) {
    var conf = typeof k.confianca === 'number' ? ' (confiança ' + Math.round(k.confianca * 100) + '%)' : '';
    c.append(el('div', 'texto fraco', 'Justificativa do modelo' + conf + ': ' + k.justificativa));
  }
  if (k && k.evidencia_confere === false) c.append(el('span', 'chip ruim', 'A evidência citada pelo modelo não está no texto do registro: não repasse a justificativa sem conferir'));
  if (r.visto_na_ultima_coleta === false) c.append(el('span', 'chip aviso', 'Não apareceu na última publicação da Anvisa: a situação pode estar desatualizada'));
  var pedido = exemplo ? null : resumir(pedidoDeResumo(r));
  if (pedido) c.append(pedido);
  return c;
}

function desenhar(d) {
  raiz.replaceChildren();
  var cab = cabecalho('Dispositivos médicos de IA recentes (Anvisa)');
  if (!d) { raiz.append(cab, el('div', 'vazio', 'Sem dados para mostrar.')); return; }
  if (d.recado) { raiz.append(cab, recado(d.recado)); return; }
  cab.append(el('span', 'sub', 'Últimos ' + d.dias + ' dias, Classe III e IV'));
  raiz.append(cab);
  if (d.fonte === 'mock') raiz.append(faixa('Dados de exemplo: não são registro real da Anvisa. Não use como informação regulatória.', 'aviso'));
  if (d.aviso) raiz.append(faixa(avisoParaPessoa(d.aviso, (d.resultados || []).length), 'aviso'));
  var lista = d.resultados || [];
  var corpo = el('div', 'corpo');
  if (!lista.length) corpo.append(el('div', 'vazio', fraseVazia(d)));
  emPartes(corpo, lista.slice(0, LIMITE_ITENS), function (r) { return item(r, d.fonte === 'mock'); });
  raiz.append(corpo);
  var pe = el('div', 'pe');
  pe.append(el('div', 'fonte', FRASE_FONTE));
  var t = 'Analisados ' + d.analisados + ' de ' + d.total + ' registros da janela; ' + lista.length + ' na lista.';
  if (d.truncado) t += ' Há registros no período que esta consulta nem olhou.';
  pe.append(el('div', '', t));
  if (d.indeterminados) pe.append(el('div', '', fraseIndeterminados(d.indeterminados)));
  if (lista.length > LIMITE_ITENS) pe.append(el('div', '', 'O texto da resposta traz todos os ' + lista.length + ' da lista.'));
  if (d.coletado_em) pe.append(el('div', '', 'Base atualizada em ' + dataHoraBR(d.coletado_em) + '.'));
  raiz.append(pe);
}

Ponte.iniciar({
  nome: 'anvisa-mcp-samd',
  aoResultado: desenhar,
  aoCancelar: function () { raiz.replaceChildren(cabecalho('Dispositivos médicos de IA recentes (Anvisa)'), el('div', 'vazio', 'A consulta foi cancelada.')); },
  aoSemHost: function () { if (!raiz.firstChild) desenhar(null); }
});
raiz.append(cabecalho('Dispositivos médicos de IA recentes (Anvisa)'), el('div', 'vazio', 'Consultando...'));
