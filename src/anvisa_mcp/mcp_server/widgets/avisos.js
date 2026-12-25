/* O campo 'aviso' é escrito para o modelo: cita parâmetro, campo e comando. O cartão é lido por uma pessoa,
 * então troca esses trechos aqui. O texto da resposta não muda. tests/test_widgets.py passa os avisos reais
 * do servidor por esta função e falha se algum termo técnico sobrar. */
function avisoParaPessoa(aviso, mostrados) {
  if (!aviso) return '';
  var quantos = mostrados === 1 ? 'só o primeiro' : 'os ' + mostrados + ' primeiros';
  return [
    [/Casaram (\d+) registros e estão aqui .*?aumente 'limite'\./,
     'São $1 registros no total, e o cartão mostra ' + quantos + '. Para ver mais, é só pedir.'],
    [/Havia (\d+) registros candidatos no período e esta chamada analisou os (\d+) mais recentes\..*?reduza 'dias'\./,
     'Há $1 registros no período, e só os $2 mais recentes foram analisados. Para ver os demais, é só pedir.'],
    [/Para varrer todos os dispositivos do período, use apenas_software=False\./,
     'Se quiser, peça a busca em todos os dispositivos do período.'],
    [/Este servidor não classifica sob demanda:.*?são 'não se sabe'\./,
     'Os marcados como "Não classificado" ainda não foram avaliados: isso não significa que não usem IA.'],
    [/Os registros com origem='llm' foram classificados agora.*?lendo a base\)\./, ''],
    [/feita por LLM lendo/, 'feita por um modelo de IA lendo'],
    [/ \(visto_na_ultima_coleta=false\)/, ''],
    [/Rode 'anvisa-cli sync'\./, '']
  ].reduce(function (texto, troca) { return texto.replace(troca[0], troca[1]); }, aviso).replace(/\s+/g, ' ').trim();
}
