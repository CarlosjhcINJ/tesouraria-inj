"""
Motor de regras da Tesouraria INJ (funções puras, sem banco de dados).

Segue o Regulamento Interno (aprovado em 31/07/2020) e as decisões
administrativas de 29/10/2026:
- Dízimo dos Dízimos: 10% da entrada de dízimos (Art. 12, § 32).
- Nivelação: +5% quando a média mensal do ano anterior passa de
  1,25 salário mínimo (Art. 13, § 2º, indexado).
- Categorias só pela entrada: plenamente formada >= 1 salário mínimo;
  em formação >= 1/3; em projeção abaixo disso. Congregação nova começa do zero.
- Fundo local: 1% por salário mínimo inteiro contido em (média − 10%),
  aplicado sobre a entrada de cada mês (Art. 12, § 34, como praticado).
- Betel: 4% do líquido depois de 10% + 5%: contribuição do pastor para pertencer à Betel,
  norma de sempre, obrigatória para todos.
- Fundo local: começa em 1% para todas e sobe 1% por salário mínimo inteiro.
- Prazo do envio: dia 5 do mês seguinte (§ 80).
"""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

MESES = ['janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho',
         'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro']

CATEGORIAS = {
    'formada': 'Plenamente formada',
    'formacao': 'Em formação',
    'projecao': 'Em projeção',
    'nova': 'Congregação nova',
}

# Valores iniciais das regras (chave, valor, início da vigência).
# Mudanças futuras entram como nova vigência, sem apagar as antigas.
REGRAS_PADRAO = [
    ('salario_minimo', 1412.00, '2024-01-01'),
    ('salario_minimo', 1518.00, '2025-01-01'),
    ('salario_minimo', 1621.00, '2026-01-01'),
    ('pct_dizimo_dizimos', 0.10, '2020-07-31'),
    ('pct_nivelacao', 0.05, '2020-07-31'),
    ('pct_betel', 0.04, '2020-07-31'),
    ('fator_nivelacao', 1.25, '2020-07-31'),
    ('fator_formacao', 1 / 3, '2020-07-31'),
    ('prazo_dia', 5, '2020-07-31'),
    ('min_invest_formada', 500.00, '2026-01-01'),
    ('min_invest_formacao', 300.00, '2026-01-01'),
    ('min_invest_projecao', 200.00, '2026-01-01'),
    ('mes_investimento', 10, '2020-07-31'),
    # Escada 2027 (modelo de contribuição aprovado em assembleia): só para o cálculo da escada,
    # não muda o fechamento mensal em uso.
    ('escada_lim1', 1, '2027-01-01'), ('escada_pct1', 0.10, '2027-01-01'),
    ('escada_lim2', 2, '2027-01-01'), ('escada_pct2', 0.15, '2027-01-01'),
    ('escada_lim3', 3, '2027-01-01'), ('escada_pct3', 0.20, '2027-01-01'),
    ('escada_lim4', 7, '2027-01-01'), ('escada_pct4', 0.30, '2027-01-01'),
    ('escada_lim5', 10, '2027-01-01'), ('escada_pct5', 0.35, '2027-01-01'),
    ('excedente_pastor', 0.30, '2027-01-01'),
    ('excedente_caixa', 0.20, '2027-01-01'),
    ('excedente_nacional', 0.50, '2027-01-01'),
    ('escada_trava', 1, '2027-01-01'),
]

REGRAS_ROTULOS = {
    'salario_minimo': 'Salário mínimo vigente (R$)',
    'pct_dizimo_dizimos': 'Dízimo dos Dízimos (fração da entrada)',
    'pct_nivelacao': 'Nivelação (fração da entrada)',
    'pct_betel': 'Associação de Pastores Betel (fração do líquido)',
    'fator_nivelacao': 'Nivelação: média acima de N salários mínimos',
    'fator_formacao': 'Em formação: média a partir de N salários mínimos',
    'prazo_dia': 'Dia limite do envio no mês seguinte',
    'min_invest_formada': 'Fundo de investimento mínimo: plenamente formada (R$)',
    'min_invest_formacao': 'Fundo de investimento mínimo: em formação (R$)',
    'min_invest_projecao': 'Fundo de investimento mínimo: em projeção (R$)',
    'mes_investimento': 'Mês em que se cobra o fundo de investimento (1 a 12)',
    **{f'escada_lim{i}': f'Escada 2027 — faixa {i}: até N salários mínimos' for i in range(1, 6)},
    **{f'escada_pct{i}': f'Escada 2027 — faixa {i}: percentual (fração)' for i in range(1, 6)},
    'excedente_pastor': 'Escada 2027 — acima do teto: parte do pastor (fração)',
    'excedente_caixa': 'Escada 2027 — acima do teto: caixa da congregação (fração)',
    'excedente_nacional': 'Escada 2027 — acima do teto: Fundo Nacional de obras novas (fração)',
    'escada_trava': 'Escada 2027 — trava de transição: 1 = ninguém paga menos que hoje, 0 = sem trava',
}

# Linhas do Relatório Econômico e os itens de lançamento (livro Envios,
# tipo Entrada) que alimentam cada uma.
LINHAS_NACIONAL = [
    ('dia_missionario', 'Oferta Dia Missionário', ['Of. Dia Missionário']),
    ('raios', 'Raios de Luz', ['Of. Raios De Luz']),
    ('dorcas', 'Oferta semestral Dorcas', ['Of. Damas Miss. Metade Ano', 'Of. Damas Miss. Fim Ano']),
    ('safras', 'Safras para Cristo', ['Of. Safras Para Cristo']),
    ('conquistadores', 'Oferta semestral Conquistadores', ['Of. Jovens Miss. Metade Ano', 'Of. Jovens Miss. Fim Ano']),
    ('investimento', 'Fundo de investimento', ['Fundo de Investimento']),
]
LINHAS_DISTRITAL = [
    ('pastor_auxiliar', 'Dízimos pastor auxiliar', ['Dízimos Pastor Auxiliar']),
    ('entradas_extras', 'Dízimos de entradas extras', ['Dízimos de Entradas Extras']),
    ('voluntarias', 'Ofertas voluntárias', ['Ofertas Voluntárias']),
    ('culto_distrital', 'Oferta culto missionário distrital', ['Of. Distrital']),
    ('voto_pastor', 'Voto pastor', ['Voto Pastor']),
    ('socio', 'Sócio missionário', ['Sócio Missionário']),
    ('votos', 'Votos', ['Votos Distritais']),
    ('outros', 'Outros', ['Outros Envios Distritais']),
]
ITENS_ENVIO = sorted({i for _, _, its in LINHAS_NACIONAL + LINHAS_DISTRITAL for i in its})


CENTAVO = Decimal('0.01')


def D(v):
    """Número como Decimal exato (float passa pelo texto: 0.1 vira 0.1, não 0.1000000000000000055)."""
    if isinstance(v, Decimal):
        return v
    return Decimal(str(v if v is not None else 0))


def centavos(v):
    """Decimal arredondado aos centavos, meio para cima (123,455 -> 123,46)."""
    return D(v).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def r2(v):
    return float(centavos(v))


def soma(valores):
    """Soma exata em Decimal, devolvida aos centavos."""
    return float(sum((D(v) for v in valores), Decimal(0)).quantize(CENTAVO, rounding=ROUND_HALF_UP))


def mes_num(nome):
    return MESES.index(nome) + 1


def classificar(media, sm, fator_formacao):
    if media >= sm:
        return 'formada'
    if media >= sm * fator_formacao:
        return 'formacao'
    return 'projecao'


def carta_anual(valores_mensais, sm, reg):
    """valores_mensais: dízimo bruto de cada mês da janela (0 = sem lançamento)."""
    vals = [v for v in valores_mensais if v and v > 0]
    total = soma(vals)
    n = len(vals)
    media = total / n if n else 0.0
    if n == 0:
        categoria = 'nova'
    else:
        categoria = classificar(media, sm, reg['fator_formacao'])
    nivelacao = n > 0 and media > sm * reg['fator_nivelacao']
    dez = r2(media * reg['pct_dizimo_dizimos'])
    saldo = r2(media - dez)
    razao = saldo / sm if sm else 0.0
    fundo_local = max(1, int(razao))   # começa em 1% para todas e sobe com o SM
    return {
        'total': r2(total), 'meses': n, 'media': r2(media), 'categoria': categoria,
        'nivelacao': nivelacao, 'dez': dez, 'saldo': saldo, 'razao': razao,
        'fundo_local_pct': fundo_local, 'betel': True, 'sm': sm,
    }


def liquidar_dizimo(bruto, comp, reg):
    """Divide o dízimo bruto do mês conforme os compromissos do ano. Contas em Decimal, centavo a centavo."""
    b = centavos(bruto)
    dd = centavos(b * D(reg['pct_dizimo_dizimos']))
    niv = centavos(b * D(reg['pct_nivelacao'])) if comp['nivelacao'] else Decimal('0.00')
    base_betel = b - dd - niv
    betel = centavos(base_betel * D(reg['pct_betel'])) if comp['betel'] else Decimal('0.00')
    # Fundo local: residual. O % do ano incide sobre o que sobra depois do Dízimo dos Dízimos, da Nivelação e do Betel.
    base_fl = base_betel - betel
    fundo_local = centavos(base_fl * D(comp['fundo_local_pct']) / 100)
    liquido = b - dd - niv - betel - fundo_local
    return {k: float(v) for k, v in {'bruto': b, 'dd': dd, 'niv': niv, 'base_betel': base_betel, 'betel': betel,
                                      'base_fl': base_fl, 'fundo_local': fundo_local, 'liquido': liquido}.items()}


# Ofertas semestrais: um departamento em maio, o outro em junho (julho fica para quem não
# conseguiu em junho); no fim do ano, novembro e dezembro. Lembrete, não obrigação.
SEMESTRAIS = {
    'dorcas': ('Dorcas', {1: 'Of. Damas Miss. Metade Ano', 2: 'Of. Damas Miss. Fim Ano'}),
    'conquistadores': ('Conquistadores', {1: 'Of. Jovens Miss. Metade Ano', 2: 'Of. Jovens Miss. Fim Ano'}),
}
MESES_SEMESTRAIS = {5: 1, 6: 1, 7: 1, 11: 2, 12: 2}
INICIO_SEMESTRAL = {1: 5, 2: 11}


def lembretes_semestrais(mes, feitos):
    """mes: 1-12. feitos: {'dorcas': bool, 'conquistadores': bool} já lançados no período do semestre."""
    sem = MESES_SEMESTRAIS.get(mes)
    if not sem:
        return []
    faltam = [nome for chave, (nome, _) in SEMESTRAIS.items() if not feitos.get(chave)]
    if not faltam:
        return []
    quem = ' e '.join(faltam)
    if mes == 7:
        return [f'Julho é o último mês para a oferta semestral de {quem} de metade do ano (para quem não conseguiu em junho).']
    if sem == 1:
        return [f'Mês das ofertas semestrais (maio e junho). Ainda não lançada: {quem}.']
    return [f'Mês das ofertas semestrais de fim de ano (novembro e dezembro). Ainda não lançada: {quem}.']


def fechar_mes(bruto, comp, envios, reg, mes=None):
    """
    bruto: dízimo bruto do mês.
    comp: compromissos do ano (categoria, nivelacao, fundo_local_pct, betel).
    envios: {item de lançamento: valor} do livro Envios no mês.
    Devolve o cálculo completo e as linhas do Relatório Econômico.
    """
    liq = liquidar_dizimo(bruto, comp, reg)
    somar = lambda itens: soma(envios.get(i, 0) for i in itens)

    nacional = [
        {'chave': 'dd', 'rotulo': 'Dízimo dos Dízimos 10%', 'valor': liq['dd'], 'base': liq['bruto']},
        {'chave': 'nivelacao', 'rotulo': 'Nivelação 5%', 'valor': liq['niv'],
         'base': liq['bruto'] if comp['nivelacao'] else None},
    ]
    for chave, rotulo, itens in LINHAS_NACIONAL:
        nacional.append({'chave': chave, 'rotulo': rotulo, 'valor': somar(itens), 'base': None})
    nacional.insert(-1, {'chave': 'betel', 'rotulo': 'Associação de Pastores Betel 4%', 'valor': liq['betel'],
                         'base': liq['base_betel'] if comp['betel'] else None})
    distrital = [{'chave': c, 'rotulo': r, 'valor': somar(i), 'base': None} for c, r, i in LINHAS_DISTRITAL]

    tot_nac = soma(l['valor'] for l in nacional)
    tot_dist = soma(l['valor'] for l in distrital)
    valores = {l['chave']: l['valor'] for l in nacional + distrital}

    avisos = []
    falta = []
    if not valores.get('dia_missionario'):
        falta.append('oferta missionária')
    if comp['categoria'] == 'formada':
        if not valores.get('raios'):
            falta.append('Raios de Luz')
        if not valores.get('safras'):
            falta.append('Safras para Cristo')
    if falta:
        avisos.append(f"Obrigatório para {CATEGORIAS[comp['categoria']].lower()}: {', '.join(falta)}.")
    minimo = reg.get('min_invest_' + comp['categoria'], 0) or 0
    mes_inv = int(reg.get('mes_investimento') or 10)
    if minimo and (mes is None or mes == mes_inv) and valores.get('investimento', 0) < minimo:
        valor_txt = f'{minimo:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')
        avisos.append(f"Fundo de investimento abaixo do mínimo de R$ {valor_txt} (obrigatório, com tolerância).")
    if bruto <= 0:
        avisos.append('Nenhum dízimo lançado neste mês.')

    return {
        'liquidacao': liq, 'nacional': nacional, 'distrital': distrital,
        'total_nacional': tot_nac, 'total_distrital': tot_dist, 'total': soma([tot_nac, tot_dist]),
        'compromisso': dict(comp), 'avisos': avisos,
    }


def prazo_envio(ano, mes, dia=5):
    """Data limite do envio referente ao mês (1-12) do ano: dia N do mês seguinte."""
    if mes == 12:
        return date(ano + 1, 1, dia)
    return date(ano, mes + 1, dia)


def meses_em_atraso(pendentes_vencidos):
    """Quantidade de meses vencidos sem envio confirmado."""
    return len(pendentes_vencidos)


def janela_carta(ano):
    """Meses usados na carta do ano: dezembro do ano retrasado a novembro do ano anterior."""
    jan = [(ano - 2, 12)] + [(ano - 1, m) for m in range(1, 12)]
    return jan


def texto_carta(nome_cong, ano, c):
    from_txt = ('Conforme o disposto no Regulamento Interno (Art. 12, §§ 32 a 35, e Art. 13)')
    brl = lambda v: ('R$ ' + f'{v:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.'))
    if c['categoria'] == 'nova':
        p1 = (f"{from_txt}, a congregação de {nome_cong} inicia suas atividades em {ano} sem histórico de entradas. "
              f"Ela começa do zero, sem aporte ao fundo local neste primeiro ano, e sua categoria será definida "
              f"pela entrada dos primeiros meses.")
    else:
        p1 = (f"{from_txt} e com base no estudo da tesouraria local de {c['meses']} meses, com média mensal de "
              f"dízimos de {brl(c['media'])}, a congregação de {nome_cong} fica classificada como "
              f"{CATEGORIAS[c['categoria']].upper()}.")
    p2 = (f"Após enviar o Dízimo dos Dízimos à Tesouraria Nacional, a congregação fará mensalmente o aporte de "
          f"{c['fundo_local_pct']}% da entrada de dízimos do mês ao fundo local, calculado à razão de 1% para cada "
          f"salário mínimo contido na média mensal do ano anterior, descontado o Dízimo dos Dízimos. "
          f"Os envios devem ser feitos até o dia 5 de cada mês.")
    return p1, p2


def lista_compromissos(c):
    L = [('Dízimo dos Dízimos à Tesouraria Nacional', '10%')]
    if c['nivelacao']:
        L.append(('Nivelação (fundo nacional de nivelação)', '5%'))
    if c['betel']:
        L.append(('Associação de Pastores Betel', '4% do líquido'))
    L.append(('Aporte ao fundo local', f"{c['fundo_local_pct']}% da entrada mensal"))
    L.append(('Oferta missionária', 'Sim'))
    if c['categoria'] == 'formada':
        L += [('Oferta Raios de Luz', 'Sim'), ('Oferta Safras para Cristo', 'Sim'),
              ('Oferta semestral de Dorcas', 'Sim'), ('Oferta semestral de Jovens', 'Sim')]
    elif c['categoria'] == 'formacao':
        L.append(('Raios de Luz e Safras para Cristo', 'A critério do pastor'))
    return L


# ---------------------------------------------------------------------------
# Escada 2027 — modelo de contribuição por faixas de salário mínimo
# (aprovado em assembleia). Cada % vale só para a parte da entrada dentro da faixa.
# Até 2 SM o que se arrecada é Dízimo dos Dízimos; acima de 2 SM é Nivelação.
# Teto do pastor no limite da última faixa; o excedente se divide em pastor / caixa / Fundo Nacional.
# Estas funções só calculam: o fechamento mensal continua com liquidar_dizimo até a mudança ser ativada.
# ---------------------------------------------------------------------------
ESCADA_PADRAO = [(1, 0.10), (2, 0.15), (3, 0.20), (7, 0.30), (10, 0.35)]
EXCEDENTE_PADRAO = {'pastor': 0.30, 'caixa': 0.20, 'nacional': 0.50}
LIMITE_DD_SM = 2   # até aqui é Dízimo dos Dízimos; acima, Nivelação


def faixas_escada(reg):
    return [(float(reg.get(f'escada_lim{i}', lim)), float(reg.get(f'escada_pct{i}', pct)))
            for i, (lim, pct) in enumerate(ESCADA_PADRAO, 1)]


def escada(entrada, sm, reg):
    """Escada aplicada a uma entrada mensal de dízimos. Contas em Decimal, ao centavo."""
    b = centavos(entrada)
    smD = D(sm)
    anterior = Decimal(0)
    faixas = []
    dd = niv = Decimal(0)
    for i, (lim, pct) in enumerate(faixas_escada(reg), 1):
        topo = smD * D(lim)
        parte = max(Decimal(0), min(b, topo) - anterior)
        valor = centavos(parte * D(pct))
        faixas.append({'n': i, 'de': float(centavos(anterior)), 'ate': float(centavos(topo)), 'lim_sm': lim,
                       'pct': pct, 'parte': float(centavos(parte)), 'valor': float(valor),
                       'destino': 'Dízimo dos Dízimos' if lim <= LIMITE_DD_SM else 'Nivelação'})
        if lim <= LIMITE_DD_SM:
            dd += valor
        else:
            niv += valor
        anterior = topo
    teto = anterior
    excedente = max(Decimal(0), b - teto)
    exc_nac = centavos(excedente * D(reg.get('excedente_nacional', EXCEDENTE_PADRAO['nacional'])))
    exc_caixa = centavos(excedente * D(reg.get('excedente_caixa', EXCEDENTE_PADRAO['caixa'])))
    exc_pastor = excedente - exc_nac - exc_caixa
    contrib = dd + niv
    return {'entrada': float(b), 'em_sm': float(b / smD) if sm else 0.0, 'faixas': faixas,
            'dd': float(dd), 'niv': float(niv), 'escada': float(contrib), 'teto': float(centavos(teto)),
            'excedente': float(centavos(excedente)), 'exc_nacional': float(exc_nac), 'exc_caixa': float(exc_caixa),
            'exc_pastor': float(centavos(exc_pastor)),
            'pct_efetivo': float(contrib / min(b, teto) * 100) if b > 0 else 0.0}


def carta_escada(valores_mensais, sm, reg_hoje, reg_novo, nivelacao_hoje=None):
    """Responsabilidades do ano com a escada, a partir dos dízimos da janela da carta.
    reg_hoje: regras atuais (para o 'paga hoje' e a trava); reg_novo: regras do ano da escada."""
    base = carta_anual(valores_mensais, sm, reg_hoje)
    media = D(base['media'])
    out = dict(base)
    if base['categoria'] == 'nova' or media <= 0:
        out.update({'nova': True, 'escada': None, 'paga_hoje': 0.0, 'paga': 0.0, 'dd': 0.0, 'niv': 0.0,
                    'diferenca': 0.0, 'pct_efetivo': 10.0, 'betel_valor': 0.0, 'fundo_local_valor': 0.0,
                    'pastor': 0.0, 'falta_piso': 0.0, 'travada': False})
        return out
    e = escada(media, sm, reg_novo)
    hoje = centavos(media * D(reg_hoje['pct_dizimo_dizimos']))
    # 'Paga hoje': a carta em vigor (se existir) diz se a congregação paga nivelação; senão, a regra atual.
    if base['nivelacao'] if nivelacao_hoje is None else nivelacao_hoje:
        hoje += centavos(media * D(reg_hoje['pct_nivelacao']))
    trava = bool(int(reg_novo.get('escada_trava', 1)))
    paga = D(e['escada'])
    travada = trava and hoje > paga
    if travada:
        paga = hoje
    dd = D(e['dd'])
    niv = paga - dd
    ate_teto = min(media, D(e['teto']))
    base_betel = ate_teto - paga + D(e['exc_pastor'])
    betel = centavos(base_betel * D(reg_novo.get('pct_betel', 0.04)))
    base_fl = base_betel - betel
    fundo = centavos(base_fl * D(base['fundo_local_pct']) / 100)
    pastor = base_fl - fundo
    falta_piso = max(Decimal(0), D(sm) - media)
    out.update({'nova': False, 'escada': e, 'paga_hoje': float(hoje), 'paga': float(centavos(paga)),
                'dd': float(dd), 'niv': float(centavos(niv)), 'diferenca': float(centavos(paga - hoje)),
                'pct_efetivo': float(paga / ate_teto * 100), 'betel_valor': float(betel),
                'fundo_local_valor': float(fundo), 'pastor': float(centavos(pastor)),
                'falta_piso': float(centavos(falta_piso)), 'travada': travada})
    return out


def lista_compromissos_escada(c, sm, reg):
    brl = lambda v: ('R$ ' + f'{v:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.'))
    pct = lambda x: (f'{x * 100:.0f}%')
    L = []
    if c.get('nova'):
        L.append(('Dízimo dos Dízimos à Tesouraria Nacional (congregação nova)', '10% da entrada'))
    else:
        ant = 0
        for lim, p in faixas_escada(reg):
            dest = 'Dízimo dos Dízimos' if lim <= LIMITE_DD_SM else 'Nivelação'
            L.append((f'{dest}: parte da entrada de {brl(ant * sm)} a {brl(lim * sm)}', pct(p)))
            ant = lim
        L.append((f'Acima de {brl(ant * sm)} (teto do pastor)',
                  f"{pct(reg.get('excedente_pastor', 0.3))} pastor · {pct(reg.get('excedente_caixa', 0.2))} caixa da congregação · "
                  f"{pct(reg.get('excedente_nacional', 0.5))} Fundo Nacional"))
    L.append(('Associação de Pastores Betel', '4% do que fica depois dos dízimos'))
    L.append(('Aporte ao fundo local', f"{c['fundo_local_pct']}% do que fica depois dos dízimos e do Betel"))
    L.append(('Oferta missionária', 'Sim'))
    if c['categoria'] == 'formada':
        L += [('Oferta Raios de Luz', 'Sim'), ('Oferta Safras para Cristo', 'Sim'),
              ('Oferta semestral de Dorcas', 'Sim'), ('Oferta semestral de Jovens', 'Sim')]
    elif c['categoria'] == 'formacao':
        L.append(('Raios de Luz e Safras para Cristo', 'A critério do pastor'))
    return L
