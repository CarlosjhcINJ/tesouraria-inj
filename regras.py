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
    'auxiliar': 'Pastor auxiliar',
}


def compromisso_auxiliar(principal_nome=''):
    """Pastor auxiliar: depende da mesma entrada da congregação; os envios dela (Dízimo dos Dízimos, Nivelação, ofertas)
    saem pelo pastor titular. A ajuda que ele recebe já vem liquidada: envia só Betel 4% da ajuda e os dízimos de entradas extras."""
    return {'categoria': 'auxiliar', 'nivelacao': False, 'fundo_local_pct': 0, 'betel': True, 'pct_nacional': None,
            'media': 0.0, 'meses': 0, 'principal': principal_nome}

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
    ('escada_trava', 0, '2027-01-01'),   # sem trava: quem recebe menos dá menos (decisão de 28/11/2026)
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


def carta_anual(valores_mensais, sm, reg, nivelacao_hoje=None):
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
    out = {
        'total': r2(total), 'meses': n, 'media': r2(media), 'categoria': categoria,
        'nivelacao': nivelacao, 'dez': dez, 'saldo': saldo, 'razao': razao,
        'fundo_local_pct': fundo_local, 'betel': True, 'sm': sm, 'pct_nacional': None,
    }
    if 'escada_pct1' in reg:
        # trava: compara com o que a congregação paga hoje (carta do ano anterior, se existir)
        # (só conta a nivelação de hoje se a média ainda passa do limite: quem caiu não fica preso nos 15%)
        out.update(pct_escada(media, sm, reg, nivelacao if nivelacao_hoje is None else (nivelacao_hoje and nivelacao), n))
    return out


def pct_escada(media, sm, reg, nivelacao_hoje, meses=1):
    """% fixo do ano (modelo 2027): o % efetivo que a escada dá sobre a média, com 1 casa decimal.
    Congregação nova: 10%. Com a trava, nunca abaixo do que pagava (10%, ou 15% com nivelação)."""
    if not meses or media <= 0:
        return {'pct_nacional': round(float(reg['pct_dizimo_dizimos']) * 100, 1), 'pct_escada_puro': None, 'travada': False}
    e = escada(media, sm, reg)
    puro = e['escada'] / min(float(media), e['teto']) * 100
    hoje = (float(reg['pct_dizimo_dizimos']) + (float(reg['pct_nivelacao']) if nivelacao_hoje else 0)) * 100
    trava = bool(int(reg.get('escada_trava', 0)))
    pct = max(puro, hoje) if trava else puro
    return {'pct_nacional': round(pct + 1e-9, 1), 'pct_escada_puro': round(puro, 2), 'travada': trava and hoje > puro,
            'nivelacao': round(pct + 1e-9, 1) > float(reg['pct_dizimo_dizimos']) * 100}


def liquidar_dizimo(bruto, comp, reg):
    """Divide o dízimo bruto do mês conforme os compromissos do ano. Contas em Decimal, centavo a centavo."""
    if comp.get('categoria') == 'auxiliar':
        # o valor lançado é a ajuda recebida, já dizimada pela congregação: só o Betel 4%
        b = centavos(bruto)
        betel = centavos(b * D(reg['pct_betel']))
        return {k: float(v) for k, v in {'bruto': b, 'dd': 0, 'niv': 0, 'base_betel': b, 'betel': betel, 'base_fl': b - betel,
                                          'fundo_local': 0, 'liquido': b - betel, 'exc_nacional': 0, 'exc_caixa': 0,
                                          'excedente': 0, 'teto': 0, 'nac': betel}.items()}
    if comp.get('pct_nacional'):
        return liquidar_pct_fixo(bruto, comp, reg)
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
                                      'base_fl': base_fl, 'fundo_local': fundo_local, 'liquido': liquido,
                                      'exc_nacional': 0, 'exc_caixa': 0, 'excedente': 0, 'teto': 0,
                                      'nac': dd + niv + betel}.items()}


def liquidar_pct_fixo(bruto, comp, reg):
    """Modelo 2027: % fixo do ano (carta) sobre a entrada do mês até o teto (10 SM de referência, acumulado no ano
    quando comp['historico'] traz as entradas dos meses anteriores).
    Dízimo dos Dízimos = 10%; Nivelação = o resto do %. O que passa do teto no mês se divide
    pastor / caixa da congregação / Fundo Nacional. Betel 4% e fundo local depois, como sempre."""
    b = centavos(bruto)
    sm = D(comp.get('salario_minimo') or reg['salario_minimo'])
    lim = D(reg.get('escada_lim5', ESCADA_PADRAO[-1][0]))
    teto = centavos(sm * lim)
    hist = comp.get('historico')
    if hist is None:
        excedente = max(Decimal(0), b - teto)
    else:
        # Teto acumulado no ano (decisão de 28/11/2026): compara o total do ano até este mês com teto × meses.
        # Mês alto que só compensa meses baixos não gera excedente; o que já foi tratado como excedente não conta de novo.
        acum, ja = Decimal(0), Decimal(0)
        for j, h in enumerate(hist, 1):
            acum += centavos(h)
            ja = max(ja, acum - teto * j)
        acum += b
        total = max(Decimal(0), acum - teto * (len(hist) + 1))
        excedente = min(b, max(Decimal(0), total - ja))
    base = b - excedente
    pct = D(comp['pct_nacional']) / 100
    nac_escada = centavos(base * pct)
    dd = min(nac_escada, centavos(base * D(reg['pct_dizimo_dizimos'])))
    niv = nac_escada - dd
    exc_nac = centavos(excedente * D(reg.get('excedente_nacional', EXCEDENTE_PADRAO['nacional'])))
    exc_caixa = centavos(excedente * D(reg.get('excedente_caixa', EXCEDENTE_PADRAO['caixa'])))
    exc_pastor = excedente - exc_nac - exc_caixa
    base_betel = base - nac_escada + exc_pastor
    betel = centavos(base_betel * D(reg['pct_betel'])) if comp.get('betel', True) else Decimal('0.00')
    base_fl = base_betel - betel
    fl_pct = centavos(base_fl * D(comp['fundo_local_pct']) / 100)
    liquido = base_fl - fl_pct
    # a parte do excedente que fica na caixa da congregação entra junto no fundo local (dinheiro da congregação)
    return {k: float(v) for k, v in {'bruto': b, 'dd': dd, 'niv': niv, 'base_betel': base_betel, 'betel': betel,
                                      'base_fl': base_fl, 'fundo_local': fl_pct + exc_caixa, 'liquido': liquido,
                                      'exc_nacional': exc_nac, 'exc_caixa': exc_caixa, 'excedente': excedente,
                                      'teto': teto, 'nac': dd + niv + exc_nac + betel}.items()}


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

    pctn = comp.get('pct_nacional')
    pct_txt = lambda x: (f'{x:.1f}'.rstrip('0').rstrip('.').replace('.', ',') + '%')
    nacional = [
        {'chave': 'dd', 'rotulo': 'Dízimo dos Dízimos 10%', 'valor': liq['dd'], 'base': liq['bruto']},
        {'chave': 'nivelacao', 'rotulo': (f'Nivelação {pct_txt(pctn - 10)} (escada {pct_txt(pctn)})' if pctn else 'Nivelação 5%'),
         'valor': liq['niv'], 'base': liq['bruto'] if (comp['nivelacao'] or (pctn and pctn > 10)) else None},
    ]
    if liq.get('exc_nacional'):
        nacional.append({'chave': 'excedente', 'rotulo': 'Fundo Nacional — excedente acima do teto (obras novas)',
                         'valor': liq['exc_nacional'], 'base': liq['excedente']})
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
    if not valores.get('dia_missionario') and comp['categoria'] != 'auxiliar':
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
    if bruto <= 0 and comp['categoria'] != 'auxiliar':
        avisos.append('Nenhum dízimo lançado neste mês.')
    media = comp.get('media') or 0
    if media > 0 and bruto > 2 * media:
        avisos.append('Entrada de dízimos acima do dobro da média do ano anterior: a Tesouraria Nacional vai conferir com o extrato '
                      'bancário. Anexe o extrato do mês.')
    if liq.get('excedente'):
        avisos.append('Entrada acima do teto do pastor (10 salários mínimos no mês): o excedente foi dividido em 30% pastor, '
                      '20% caixa da congregação e 50% Fundo Nacional de obras novas.')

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
    if c['categoria'] == 'auxiliar':
        p1 = (f"{from_txt}, o pastor de {nome_cong} atua como PASTOR AUXILIAR"
              + (f" da congregação de {c['principal']}" if c.get('principal') else '') +
              ", que depende da mesma entrada de dízimos. Os envios da congregação (Dízimo dos Dízimos, Nivelação e ofertas) são "
              "feitos pelo pastor titular, e a ajuda que o pastor auxiliar recebe já vem liquidada.")
        p2 = ("Por isso, o pastor auxiliar envia à Tesouraria apenas 4% da ajuda recebida para a Associação de Pastores Betel e "
              "os dízimos de suas entradas extras (pessoais), até o dia 5 de cada mês.")
        return p1, p2
    if c['categoria'] == 'nova':
        p1 = (f"{from_txt}, a congregação de {nome_cong} inicia suas atividades em {ano} sem histórico de entradas. "
              f"Ela começa do zero, sem aporte ao fundo local neste primeiro ano, e sua categoria será definida "
              f"pela entrada dos primeiros meses.")
    else:
        p1 = (f"{from_txt} e com base no estudo da tesouraria local de {c['meses']} meses, com média mensal de "
              f"dízimos de {brl(c['media'])}, a congregação de {nome_cong} fica classificada como "
              f"{CATEGORIAS[c['categoria']].upper()}.")
    if c.get('pct_nacional'):
        pct = f"{c['pct_nacional']:.1f}".replace('.', ',')
        p2 = (f"Conforme o modelo de contribuição aprovado em assembleia, o envio mensal à Tesouraria Nacional em {ano} será de "
              f"{pct}% da entrada de dízimos de cada mês (Dízimo dos Dízimos de 10% e Nivelação de {c['pct_nacional'] - 10:.1f}%)"
              .replace('.', ',', 1) +
              f", calculado pela escada de faixas de salário mínimo sobre a média do ano anterior: quem recebe mais contribui "
              f"mais e quem recebe menos contribui menos. A Nivelação forma o fundo que garante que nenhum pastor fique com "
              f"sustento abaixo de um salário mínimo. O teto do pastor é de 10 salários "
              f"mínimos por mês: em qualquer mês em que a entrada passar desse valor, a parte que passar se divide em 30% para o "
              f"pastor, 20% para a caixa da congregação e 50% para o Fundo Nacional de obras novas, sem crédito nem dívida entre os meses. Depois dos dízimos, envia 4% à Associação de Pastores Betel e faz o aporte de "
              f"{c['fundo_local_pct']}% ao fundo local. Os envios devem ser feitos até o dia 5 de cada mês.")
        return p1, p2
    p2 = (f"Após enviar o Dízimo dos Dízimos à Tesouraria Nacional, a congregação fará mensalmente o aporte de "
          f"{c['fundo_local_pct']}% da entrada de dízimos do mês ao fundo local, calculado à razão de 1% para cada "
          f"salário mínimo contido na média mensal do ano anterior, descontado o Dízimo dos Dízimos. "
          f"Os envios devem ser feitos até o dia 5 de cada mês.")
    return p1, p2


def lista_compromissos(c):
    if c['categoria'] == 'auxiliar':
        return [('Associação de Pastores Betel', '4% da ajuda recebida'),
                ('Dízimos de entradas extras (pessoais)', '10%'),
                ('Dízimo dos Dízimos, Nivelação e ofertas', 'Pelo pastor titular' + (f" de {c['principal']}" if c.get('principal') else ''))]
    L = [('Dízimo dos Dízimos à Tesouraria Nacional', '10%')]
    if c.get('pct_nacional'):
        fmt = lambda x: f'{x:.1f}'.replace('.', ',') + '%'
        if c['pct_nacional'] > 10:
            L.append(('Nivelação: fundo para que nenhum pastor fique abaixo de 1 salário mínimo', fmt(c['pct_nacional'] - 10)))
        L.append(('Total à Tesouraria Nacional (fixo no ano)', fmt(c['pct_nacional']) + ' da entrada do mês'))
        L.append(('Acima do teto do pastor (10 salários mínimos no mês)', '30% pastor · 20% caixa · 50% Fundo Nacional'))
    elif c['nivelacao']:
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
    """Responsabilidades do ano com o modelo 2027: % fixo do ano (escada sobre a média, com trava),
    aplicado à média como estimativa mensal. reg_hoje: regras do ano anterior; reg_novo: regras do ano."""
    base = carta_anual(valores_mensais, sm, reg_hoje)
    reg = dict(reg_hoje, **reg_novo)
    niv_hoje = base['nivelacao'] if nivelacao_hoje is None else (nivelacao_hoje and base['nivelacao'])
    out = dict(base)
    out.update(pct_escada(base['media'], sm, reg, niv_hoje, base['meses']))
    media = D(base['media'])
    hoje = centavos(media * D(reg_hoje['pct_dizimo_dizimos']))
    if niv_hoje:
        hoje += centavos(media * D(reg_hoje['pct_nivelacao']))
    if base['categoria'] == 'nova' or media <= 0:
        out.update({'nova': True, 'escada': None, 'paga_hoje': 0.0, 'paga': 0.0, 'dd': 0.0, 'niv': 0.0, 'diferenca': 0.0,
                    'pct_efetivo': out['pct_nacional'], 'betel_valor': 0.0, 'fundo_local_valor': 0.0, 'pastor': 0.0,
                    'falta_piso': 0.0})
        return out
    comp = {'pct_nacional': out['pct_nacional'], 'fundo_local_pct': base['fundo_local_pct'], 'betel': True,
            'salario_minimo': sm}
    liq = liquidar_pct_fixo(media, comp, reg)
    paga = D(liq['dd']) + D(liq['niv'])
    out.update({'nova': False, 'escada': escada(media, sm, reg), 'paga_hoje': float(hoje), 'paga': float(paga),
                'dd': liq['dd'], 'niv': liq['niv'], 'diferenca': float(centavos(paga - hoje)),
                'pct_efetivo': out['pct_nacional'], 'betel_valor': liq['betel'], 'fundo_local_valor': liq['fundo_local'],
                'pastor': liq['liquido'], 'falta_piso': float(centavos(max(Decimal(0), D(sm) - media)))})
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
