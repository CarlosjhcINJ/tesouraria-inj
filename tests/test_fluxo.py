"""
Testes do fluxo completo, com os números reais de Vila Ramos (setembro de 2026).
Rodar: python -m pytest -q
Com Postgres: DATABASE_URL=postgresql://... python -m pytest -q
"""
import io
from datetime import date
import os
import re
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

if not os.environ.get('DATABASE_URL'):
    os.environ['SQLITE_PATH'] = os.path.join(tempfile.mkdtemp(), 'teste.db')
os.environ['ADMIN_USUARIO'] = 'nacional'
os.environ['ADMIN_SENHA'] = 'senha-forte-123'
os.environ['COOKIE_SECURE'] = '0'

import app as appmod  # noqa: E402
import regras as R  # noqa: E402

PDF = b'%PDF-1.4\n% comprovante de teste\n'


@pytest.fixture(scope='module')
def app():
    appmod.app.config['TESTING'] = True
    appmod.app.config['TESTING_SEM_CSRF'] = True
    return appmod.app


def entrar(app, usuario, senha):
    c = app.test_client()
    r = c.post('/login', data={'usuario': usuario, 'senha': senha})
    assert r.status_code == 302, r.data[:300]
    return c


# ── Motor de regras ─────────────────────────────────────────
def test_carta_vila_ramos_2026():
    meses = [6774.70, 5522.40, 6315.00, 4477.00, 3181.50, 5218.40, 3450.60, 3450.00, 5204.70, 7361.40, 8650.00, 0]
    reg = {'pct_dizimo_dizimos': .10, 'fator_formacao': 1 / 3, 'fator_nivelacao': 1.25}
    c = R.carta_anual(meses, 1518, reg)
    assert c['media'] == 5418.70
    assert c['categoria'] == 'formada'
    assert c['fundo_local_pct'] == 3
    assert c['nivelacao'] is True


def test_categorias_pela_entrada():
    reg = {'pct_dizimo_dizimos': .10, 'fator_formacao': 1 / 3, 'fator_nivelacao': 1.25}
    assert R.carta_anual([0] * 12, 1621, reg)['categoria'] == 'nova'
    assert R.carta_anual([0] * 12, 1621, reg)['fundo_local_pct'] == 1
    assert R.carta_anual([500], 1621, reg)['categoria'] == 'projecao'
    assert R.carta_anual([600], 1621, reg)['categoria'] == 'formacao'
    assert R.carta_anual([1621], 1621, reg)['categoria'] == 'formada'


def test_fechamento_vila_ramos_setembro():
    reg = {'pct_dizimo_dizimos': .10, 'pct_nivelacao': .05, 'pct_betel': .04, 'min_invest_formada': 500}
    comp = {'categoria': 'formada', 'nivelacao': True, 'fundo_local_pct': 3, 'betel': True}
    envios = {'Of. Dia Missionário': 817.80, 'Of. Raios De Luz': 457.60, 'Of. Safras Para Cristo': 115.20,
              'Of. Distrital': 150.00, 'Voto Pastor': 50.00}
    calc = R.fechar_mes(7736.47, comp, envios, reg)
    liq = calc['liquidacao']
    assert (liq['dd'], liq['niv'], liq['betel'], liq['fundo_local']) == (773.65, 386.82, 263.04, 189.39)
    assert liq['liquido'] == 6123.57
    assert calc['total'] == 3014.11   # igual ao relatório e ao comprovante reais
    assert any('Fundo de investimento' in a for a in calc['avisos'])


def test_prazo():
    assert str(R.prazo_envio(2026, 9)) == '2026-10-05'
    assert str(R.prazo_envio(2026, 12)) == '2027-01-05'


# ── Fluxo completo no sistema ───────────────────────────────
def test_fluxo_completo(app):
    adm = entrar(app, 'nacional', 'senha-forte-123')
    r = adm.post('/admin/nova', data={'nome': 'Vila Ramos/SP',
                                     'tes_nome': 'José Antonio Cervera', 'tes_usuario': 'vr.tesouraria', 'tes_senha': 'tesoureiro123',
                                     'pas_nome': 'Carlos Javier Hernández', 'pas_usuario': 'vr.pastor', 'pas_senha': 'pastor12345'})
    assert r.status_code == 302
    with appmod.get_db() as conn:
        cid = conn.execute("SELECT id FROM congregacoes WHERE nome='Vila Ramos/SP'").fetchone()['id']
        # dízimos de 2025 (carta real) para o sistema calcular a carta de 2026
        for i, v in enumerate([6774.70, 5522.40, 6315.00, 4477.00, 3181.50, 5218.40, 3450.60, 3450.00, 5204.70, 7361.40, 8650.00]):
            conn.execute('INSERT INTO dizimos (cong_id, dizimo_bruto, mes, ano) VALUES (?,?,?,?)', (cid, v, R.MESES[i], 2025))
    # salário mínimo de 2025 é a base da carta de 2026
    r = adm.post('/nacional/cartas', data={'ano': 2026, 'acao': 'emitir', 'cong_id': cid})
    assert r.status_code == 302
    with appmod.get_db() as conn:
        c = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=2026', (cid,)).fetchone()
    assert (c['categoria'], c['fundo_local_pct'], c['nivelacao'], c['betel']) == ('formada', 3, 1, 1)

    pas = entrar(app, 'vr.pastor', 'pastor12345')
    assert pas.post('/carta/2026/confirmar').status_code == 302

    tes = entrar(app, 'vr.tesouraria', 'tesoureiro123')
    # o pastor não lança
    assert pas.post('/dizimos', data={'dizimo_bruto': '100', 'mes': 'setembro', 'ano': 2026}).status_code == 403
    tes.post('/dizimos', data={'dizimo_bruto': '7.736,47', 'mes': 'setembro', 'ano': 2026})
    for item, valor in [('Of. Dia Missionário', '817,80'), ('Of. Raios De Luz', '457,60'),
                        ('Of. Safras Para Cristo', '115,20'), ('Of. Distrital', '150,00'), ('Voto Pastor', '50,00')]:
        r = tes.post('/lancamentos', data={'livro': 'Envios', 'tipo': 'Entrada', 'item': item, 'valor': valor,
                                           'mes': 'setembro', 'ano': 2026})
        assert r.status_code == 302
    # uma despesa local com comprovante
    tes.post('/lancamentos', data={'livro': 'FundoLocal', 'tipo': 'Saída', 'item': 'Conta de Luz',
                                   'valor': '210,00', 'mes': 'setembro', 'ano': 2026, 'confirmo_negativo': '1',
                                   'anexo': (io.BytesIO(PDF), 'conta-luz.pdf', 'application/pdf')},
             content_type='multipart/form-data')

    pagina = tes.get('/fechamento?ano=2026&mes=9').get_data(as_text=True)
    assert 'R$ 3.014,11' in pagina

    assert tes.post('/fechamento/fechar', data={'ano': 2026, 'mes': 9}).status_code == 302
    with appmod.get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE cong_id=? AND ano=2026 AND mes=9', (cid,)).fetchone()
    assert f['status'] == 'aprovado' and f['total'] == 3014.11   # fecha e já pode depositar

    # mês travado: não aceita lançamento nem dízimo
    tes.post('/lancamentos', data={'livro': 'FundoLocal', 'tipo': 'Entrada', 'item': 'Outras Ofertas',
                                   'valor': '10', 'mes': 'setembro', 'ano': 2026})
    with appmod.get_db() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM transacoes WHERE cong_id=? AND item='Outras Ofertas'", (cid,)).fetchone()['n']
    assert n == 0

    # não espera aprovação do pastor

    # comprovante errado é recusado
    tes.post(f"/fechamento/{f['id']}/comprovante", data={'valor': '3.000,00', 'data': '2026-10-07',
             'arquivo': (io.BytesIO(PDF), 'tev.pdf', 'application/pdf')}, content_type='multipart/form-data')
    with appmod.get_db() as conn:
        assert conn.execute('SELECT status FROM fechamentos WHERE id=?', (f['id'],)).fetchone()['status'] == 'aprovado'
    tes.post(f"/fechamento/{f['id']}/comprovante", data={'valor': '3.014,11', 'data': '2026-10-07',
             'arquivo': (io.BytesIO(PDF), 'tev.pdf', 'application/pdf')}, content_type='multipart/form-data')
    with appmod.get_db() as conn:
        assert conn.execute('SELECT status FROM fechamentos WHERE id=?', (f['id'],)).fetchone()['status'] == 'enviado'
        gerados = conn.execute('SELECT * FROM transacoes WHERE origem=?', (f"fechamento:{f['id']}",)).fetchall()
    itens = {g['item']: g['valor'] for g in gerados}
    assert itens['Envio Dízimo dos Dízimos 10%'] == 773.65
    assert itens['Aporte ao fundo local'] == 189.39  # fundo local residual: 3% de (bruto − DD − nivelação − Betel)
    assert itens['Sustento pastoral'] == 6123.57

    # relatório econômico e comprovante
    rel = tes.get(f"/fechamento/{f['id']}/relatorio").get_data(as_text=True)
    assert 'R$ 3.014,11' in rel and 'base R$ 6.576,00' in rel and 'logo-inj.png' in rel
    assert tes.get(f"/fechamento/{f['id']}/comprovante.arquivo").data == PDF

    # visão nacional e confirmação de recebimento
    painel = adm.get('/nacional/envios?ano=2026').get_data(as_text=True)
    assert 'Vila Ramos/SP' in painel
    conf = adm.get(f"/nacional/conferir/{f['id']}").get_data(as_text=True)
    assert 'R$ 3.014,11' in conf and 'confere com o relatório' in conf and 'Aprovar' in conf
    assert 'Nenhum envio aprovado' in adm.get('/nacional/livro?ano=2026').get_data(as_text=True)
    adm.post(f"/nacional/fechamento/{f['id']}/receber", data={'seguir': '1'})
    livro = adm.get('/nacional/livro?ano=2026').get_data(as_text=True)
    assert 'R$ 773,65' in livro and 'Vila Ramos/SP' in livro and 'R$ 3.014,11' in livro
    xl = adm.get('/nacional/livro.xlsx?ano=2026')
    assert xl.status_code == 200 and xl.data[:2] == b'PK'
    with appmod.get_db() as conn:
        assert conn.execute('SELECT status FROM fechamentos WHERE id=?', (f['id'],)).fetchone()['status'] == 'recebido'

    # depois de recebido, o pastor não reabre
    pas.post(f"/fechamento/{f['id']}/reabrir", data={'motivo': 'teste de reabertura'})
    with appmod.get_db() as conn:
        assert conn.execute('SELECT 1 FROM fechamentos WHERE id=?', (f['id'],)).fetchone()

    # outro mês: fechar e reabrir com motivo apaga os lançamentos gerados
    tes.post('/dizimos', data={'dizimo_bruto': '5000', 'mes': 'outubro', 'ano': 2026})
    tes.post('/fechamento/fechar', data={'ano': 2026, 'mes': 10})
    with appmod.get_db() as conn:
        f10 = conn.execute('SELECT id FROM fechamentos WHERE cong_id=? AND ano=2026 AND mes=10', (cid,)).fetchone()
    pas.post(f"/fechamento/{f10['id']}/reabrir", data={'motivo': 'faltou lançar a oferta missionária'})
    with appmod.get_db() as conn:
        assert not conn.execute('SELECT 1 FROM fechamentos WHERE id=?', (f10['id'],)).fetchone()

    # a nacional devolve com motivo: o mês reabre e o tesoureiro vê o motivo
    tes.post('/fechamento/fechar', data={'ano': 2026, 'mes': 10})
    with appmod.get_db() as conn:
        f10 = conn.execute('SELECT id FROM fechamentos WHERE cong_id=? AND ano=2026 AND mes=10', (cid,)).fetchone()
    adm.post(f"/nacional/fechamento/{f10['id']}/devolver", data={'motivo': 'depósito não apareceu no extrato'})
    with appmod.get_db() as conn:
        assert not conn.execute('SELECT 1 FROM fechamentos WHERE id=?', (f10['id'],)).fetchone()
        assert not conn.execute('SELECT 1 FROM transacoes WHERE origem=?', (f"fechamento:{f10['id']}",)).fetchone()
    tela = tes.get('/fechamento?ano=2026&mes=10').get_data(as_text=True)
    assert 'depósito não apareceu no extrato' in tela
    tes.post('/fechamento/fechar', data={'ano': 2026, 'mes': 10})
    assert 'depósito não apareceu no extrato' not in tes.get('/fechamento?ano=2026&mes=10').get_data(as_text=True)
    # o tesoureiro local não pode devolver nem aprovar
    with appmod.get_db() as conn:
        f10 = conn.execute('SELECT id FROM fechamentos WHERE cong_id=? AND ano=2026 AND mes=10', (cid,)).fetchone()
    tes.post(f"/nacional/fechamento/{f10['id']}/devolver", data={'motivo': 'tentativa indevida'})
    with appmod.get_db() as conn:
        assert conn.execute('SELECT 1 FROM fechamentos WHERE id=?', (f10['id'],)).fetchone()
    pas.post(f"/fechamento/{f10['id']}/reabrir", data={'motivo': 'limpar para os próximos testes'})
    with appmod.get_db() as conn:
        aud = conn.execute("SELECT detalhe FROM auditoria WHERE acao='fechamento.reabrir'").fetchone()
    assert 'faltou lançar' in aud['detalhe']

    # todas as páginas abrem para cada perfil
    for cli, paginas in [
        (tes, ['/', '/lancamentos', '/dizimos', '/fechamento', '/carta?ano=2026', '/orcamento', '/relatorio',
               '/configuracoes', '/minha-conta', '/tutorial', '/exportar/excel?ano=2026', '/lancar', '/lancar?tipo=Entrada',
               '/lancar?tipo=Saída', '/visao-geral', '/lancamentos?livro=Projetos', '/livro-do-mes?ano=2026&mes=9']),
        (pas, ['/', '/lancamentos', '/dizimos', '/fechamento?ano=2026&mes=9', '/carta?ano=2026']),
        (adm, ['/nacional/envios', '/nacional/livro', '/nacional/livro?ano=2025', '/nacional/cartas?ano=2027', '/nacional/regras', '/admin', '/nacional/auditoria',
               f'/nacional/carta/{cid}/2026', '/nacional/escada?ano=2027', '/nacional/escada?ano=2027&entrada=8957,64',
               f'/nacional/escada/{cid}/2027']),
    ]:
        for p in paginas:
            r = cli.get(p, follow_redirects=True)
            assert r.status_code == 200, (p, r.status_code)

    # congregação não vê o painel nacional
    r = tes.get('/nacional/envios')
    assert r.status_code == 302


def test_seguranca(app):
    c = app.test_client()
    # sem senha fixa no código
    assert 'admin123' not in open(os.path.join(ROOT, 'app.py'), encoding='utf-8').read()
    # bloqueio depois de 5 tentativas erradas
    for _ in range(5):
        c.post('/login', data={'usuario': 'nacional', 'senha': 'errada'})
    r = c.post('/login', data={'usuario': 'nacional', 'senha': 'senha-forte-123'})
    assert r.status_code == 200 and 'Muitas tentativas' in r.get_data(as_text=True)
    # formulário sem token CSRF é recusado
    app.config['TESTING_SEM_CSRF'] = False
    try:
        c2 = app.test_client()
        r = c2.post('/login', data={'usuario': 'vr.tesouraria', 'senha': 'tesoureiro123'})
        assert r.status_code == 302 and '/inicio' not in r.headers['Location']
        pagina = c2.get('/login').get_data(as_text=True)
        token = re.search(r'name="csrf_token" value="([^"]+)"', pagina).group(1)
        r = c2.post('/login', data={'usuario': 'vr.tesouraria', 'senha': 'tesoureiro123', 'csrf_token': token})
        assert r.status_code == 302 and r.headers['Location'].endswith('/inicio')
    finally:
        app.config['TESTING_SEM_CSRF'] = True


def test_foto_de_comprovante_e_reduzida(app):
    from PIL import Image
    big = io.BytesIO()
    Image.new('RGB', (4000, 3000), (200, 30, 30)).save(big, 'PNG')
    with app.test_request_context('/', method='POST', data={'anexo': (io.BytesIO(big.getvalue()), 'foto.png', 'image/png')},
                                  content_type='multipart/form-data'):
        a = appmod._ler_anexo('anexo')
    assert a['tipo'] == 'image/jpeg' and a['nome'] == 'foto.jpg'
    assert len(a['dados']) < 300 * 1024
    assert Image.open(io.BytesIO(a['dados'])).size[0] <= 1600


def test_inicio_guiado_e_livro_do_mes(app):
    tes = entrar(app, 'vr.tesouraria', 'tesoureiro123')
    inicio = tes.get('/?ano=2026&mes=9').get_data(as_text=True)
    assert 'Os lançamentos começam aqui' in inicio and '>ENTRADA<' in inicio and '>SAÍDA<' in inicio and 'Orçamento do ano' in inicio
    r = tes.post('/lancamentos', data={'livro': 'Projetos', 'tipo': 'Entrada', 'item': 'Brechó', 'valor': '85,50',
                                       'mes': 'novembro', 'ano': 2026, 'data_registro': '02/11/2026', 'voltar': 'lancar'})
    assert '/lancar' in r.headers['Location']
    livro = tes.get('/livro-do-mes?ano=2026&mes=9').get_data(as_text=True)
    assert 'LIVRO CAIXA DO MÊS' in livro and 'Conta de Luz' in livro and 'Saldo anterior' in livro
    assert 'Brechó' in tes.get('/livro-do-mes?ano=2026&mes=11').get_data(as_text=True)


def test_admin_abre_congregacao(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    adm = entrar(app, 'nacional', 'senha-forte-123')
    with appmod.get_db() as conn:
        cid = conn.execute("SELECT id FROM congregacoes WHERE nome='Vila Ramos/SP'").fetchone()['id']
    assert adm.get(f'/ver/{cid}').status_code == 302
    pagina = adm.get('/').get_data(as_text=True)
    assert 'Vila Ramos/SP' in pagina and '>ENTRADA<' in pagina
    assert adm.get('/lancar?tipo=Saída').status_code == 200
    adm.get('/ver/nacional')
    assert adm.get('/').status_code == 302


def test_recibo_configuracao_balanco_e_impressao(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    tes = entrar(app, 'vr.tesouraria', 'tesoureiro123')
    # nomes dos responsáveis
    r = tes.post('/configuracoes', data={'acao': 'dados', 'nome_congregacao': 'Vila Ramos/SP', 'nome_pastor': 'Pr. Fulano de Tal',
                                         'nome_tesoureiro': 'Irmã Beltrana', 'ano_atual': 2026, 'saldo_ano_anterior': '1.000,00'})
    assert r.status_code == 302
    cfg = tes.get('/configuracoes?ano=2026').get_data(as_text=True)
    assert 'Pr. Fulano de Tal' in cfg and 'Confirmada pelo pastor' in cfg  # carta 2026 já confirmada: travada p/ tesoureiro
    assert 'porcentagens' in tes.post('/configuracoes', data={'acao': 'porcentagens', 'ano': 2026, 'categoria': 'nova'},
                                      follow_redirects=True).get_data(as_text=True).lower()
    with appmod.get_db() as conn:
        assert conn.execute("SELECT categoria FROM compromissos WHERE ano=2026").fetchone()['categoria'] == 'formada'
    # ano sem carta: congregação informa, pastor confirma
    # ano sem carta: com os dízimos do ano anterior o sistema define classificação e liquidação
    dados = {'acao': 'porcentagens', 'ano': 2027}
    dados.update({f'm{i}': '900,00' for i in range(12)})   # média 900 (SM 2026 = 1.621): em formação, com Betel (obrigatório para todas)
    tes.post('/configuracoes', data=dados)
    with appmod.get_db() as conn:
        c = conn.execute("SELECT * FROM compromissos WHERE ano=2027").fetchone()
        assert (c['categoria'], c['fundo_local_pct'], c['betel'], c['nivelacao'], c['confirmado_em'], c['meses']) == ('formacao', 1, 1, 0, None, 12)
    pas = entrar(app, 'vr.pastor', 'pastor12345')
    dados.update({f'm{i}': '2.500,00' for i in range(12)})  # 2.500 > 1,25 SM: formada, nivelação, Betel, fundo 1%
    pas.post('/configuracoes', data=dados)
    with appmod.get_db() as conn:
        c = conn.execute("SELECT * FROM compromissos WHERE ano=2027").fetchone()
        assert (c['categoria'], c['fundo_local_pct'], c['betel'], c['nivelacao']) == ('formada', 1, 1, 1) and c['confirmado_em']
        # 2027 usa a escada, sem trava: 2.500 (1,54 SM) dá 11,8%
        assert c['pct_nacional'] == 11.8
    # dízimo de janeiro/2027 liquidado com o % fixo do ano e a página do fechamento abre com a escada
    tes.post('/dizimos', data={'dizimo_bruto': '2.000,00', 'mes': 'janeiro', 'ano': 2027, 'data_registro': '10/01/2027'})
    with appmod.get_db() as conn:
        d = conn.execute("SELECT * FROM dizimos WHERE ano=2027").fetchone()
        assert abs(d['pct_nacional'] - 0.118) < 1e-9
    fe = tes.get('/fechamento?ano=2027&mes=1').get_data(as_text=True)
    assert 'escada 11,8%' in fe
    with appmod.get_db() as conn:
        conn.execute("DELETE FROM dizimos WHERE ano=2027")
    assert 'já foram confirmadas' in tes.post('/configuracoes', data=dados, follow_redirects=True).get_data(as_text=True)
    # lançamento com nome -> recibo com valor por extenso e nomes
    r = tes.post('/lancamentos', data={'livro': 'FundoLocal', 'tipo': 'Saída', 'item': 'Conta de Luz', 'valor': '1.250,50',
                                       'mes': 'outubro', 'ano': 2026, 'pessoa': 'Sabesp', 'confirmo_negativo': '1', 'voltar': 'lancar'})
    tid = int(r.headers['Location'].split('ultimo=')[1])
    assert 'Imprimir recibo' in tes.get(r.headers['Location']).get_data(as_text=True)
    rec = tes.get(f'/recibo/lancamento/{tid}').get_data(as_text=True)
    assert 'mil duzentos e cinquenta reais e cinquenta centavos' in rec and 'Sabesp' in rec and 'Irmã Beltrana' in rec
    with appmod.get_db() as conn:
        did = conn.execute('SELECT id FROM dizimos ORDER BY id LIMIT 1').fetchone()['id']
    assert 'Dízimos' in tes.get(f'/recibo/dizimo/{did}').get_data(as_text=True)
    assert tes.get('/recibo/lancamento/999999').status_code == 302
    # livros, balanço e central de impressão
    ano = tes.get('/livro-do-mes?ano=2026&periodo=ano').get_data(as_text=True)
    assert 'LIVRO CAIXA DO ANO' in ano and 'Pr. Fulano de Tal' in ano and 'Conta de Luz' in ano
    so = tes.get('/livro-do-mes?ano=2026&mes=10&livro=Projetos').get_data(as_text=True)
    assert 'LIVRO PROJETOS' in so and 'Sabesp' not in so
    bal = tes.get('/balanco?ano=2026').get_data(as_text=True)
    assert 'Balanço por livro' in bal and 'g-mensal' in bal and 'Sustento pastoral' in bal
    assert tes.get('/balanco?ano=2026&mes=9').status_code == 200
    assert 'Relatório dos envios' in tes.get('/imprimir?ano=2026&mes=9').get_data(as_text=True)


def test_valor_extenso():
    assert appmod.valor_extenso(3014.11) == 'três mil e quatorze reais e onze centavos'
    assert appmod.valor_extenso(100) == 'cem reais'
    assert appmod.valor_extenso(1) == 'um real'


def test_cadastro_obrigatorio_livro_excel_e_tutorial(app):
    import openpyxl
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    adm = entrar(app, 'nacional', 'senha-forte-123')
    adm.post('/admin/nova', data={'nome': 'Nova Esperança', 'tes_nome': 'Maria Souza', 'tes_usuario': 'ne.tes', 'tes_senha': 'tesoureiro123',
                                  'pas_nome': 'Pr. João', 'pas_usuario': 'ne.pas', 'pas_senha': 'pastor12345'})
    tes = entrar(app, 'ne.tes', 'tesoureiro123')
    # nomes já vêm da criação; sem a classificação do ano, nada é liberado
    r = tes.get('/lancar?tipo=Entrada')
    assert r.status_code == 302 and '/configuracoes' in r.headers['Location']
    r = tes.post('/lancamentos', data={'livro': 'FundoLocal', 'tipo': 'Entrada', 'item': 'Votos', 'valor': '10', 'mes': 'outubro', 'ano': date.today().year})
    assert '/configuracoes' in r.headers['Location']
    assert '/configuracoes' in tes.get('/dizimos').headers['Location']
    pagina = tes.get('/configuracoes').get_data(as_text=True)
    assert 'Maria Souza' in pagina and 'Pr. João' in pagina
    # congregação nova: tudo em zero, começa do zero
    tes.post('/configuracoes', data={'acao': 'porcentagens', 'ano': date.today().year})
    with appmod.get_db() as conn:
        c = conn.execute("SELECT c.* FROM compromissos c JOIN congregacoes g ON g.id=c.cong_id WHERE g.nome='Nova Esperança'").fetchone()
        assert c['categoria'] == 'nova' and c['fundo_local_pct'] == 1
    # salvo pelo tesoureiro: já liberado, sem esperar o pastor
    pag = tes.get('/lancar?tipo=Saída').get_data(as_text=True)
    assert 'Em qual <b>livro</b>' in pag and 'livro-escolha' in pag
    # exportação
    r = tes.get(f'/exportar/excel?ano={date.today().year}')
    wb = openpyxl.load_workbook(io.BytesIO(r.data))
    assert wb.sheetnames[:3] == ['Cadastro', 'Lançamentos', 'Caixa local'] and 'Dízimos' in wb.sheetnames and 'Balanço' in wb.sheetnames
    assert 'Ordem do trabalho'.lower() in tes.get('/tutorial').get_data(as_text=True).lower()


def test_itens_completos_e_nomes_antigos(app):
    # itens da planilha de exemplo e do sistema antigo
    for item in ('Conta de Água', 'Conta de Luz', 'Tarifas Bancárias', 'IPTU da Igreja', 'Visitas Pastorais',
                 'Poupança para Assembleia de Pastores', 'Transferência para o Fundo de Construção'):
        assert item in appmod.CATEGORIAS['FundoLocal']['Saída']
    assert 'Oferta das Crianças' in appmod.CATEGORIAS['FundoLocal']['Entrada']
    for item in ('Of. Raios De Luz', 'Of. Safras Para Cristo', 'Of. Dia Missionário', 'Of. Damas Miss. Metade Ano',
                 'Of. Jovens Miss. Fim Ano', 'Of. Distrital', 'Sócio Missionário', 'Fundo de Investimento'):
        assert item in appmod.CATEGORIAS['Envios']['Entrada']
    saidas_orc = [i for _, its in appmod.ORC_GRUPOS['Saída'] for i in its]
    assert 'Envio: Raios de Luz' in saidas_orc and 'Sustento pastoral' in saidas_orc
    # nome antigo vira o atual
    with appmod.get_db() as conn:
        conn.execute("INSERT INTO transacoes (cong_id,livro,tipo,item,valor,mes,ano) VALUES (1,'FundoLocal','Saída','Aluguel Salão',10,'janeiro',2026)")
    appmod.init_db()
    with appmod.get_db() as conn:
        assert not conn.execute("SELECT 1 FROM transacoes WHERE item='Aluguel Salão'").fetchone()
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    tes = entrar(app, 'vr.tesouraria', 'tesoureiro123')
    pag = tes.get('/lancar?tipo=Saída').get_data(as_text=True)
    assert 'saídas do livro Envios' in pag and 'Raios de Luz' in pag
    orc = tes.get('/orcamento?ano=2026').get_data(as_text=True)
    assert 'Liquidação dos dízimos' in orc and 'Envio: Safras para Cristo' in orc


def test_nacional_renomeia_usuario_e_abre_congregacao(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    adm = entrar(app, 'nacional', 'senha-forte-123')
    with appmod.get_db() as conn:
        uid = conn.execute("SELECT id FROM usuarios WHERE usuario='nacional'").fetchone()['id']
    # nome de usuário já usado: mensagem diz quem usa
    r = adm.post('/admin/nova', data={'nome': 'Teste Dup', 'tes_nome': 'X', 'tes_usuario': 'nacional', 'tes_senha': 'tesoureiro123'},
                 follow_redirects=True)
    assert 'já é usado por' in r.get_data(as_text=True)
    # a nacional troca o próprio usuário e libera o nome antigo
    adm.post(f'/admin/usuario/{uid}/editar', data={'nome': 'Tesouraria Nacional', 'usuario': 'tesouraria.nacional'})
    r = adm.post('/admin/nova', data={'nome': 'Jardim Teste', 'tes_nome': 'Ana', 'tes_usuario': 'nacional', 'tes_senha': 'tesoureiro123'})
    assert '/ver/' in r.headers['Location']           # entra direto na congregação criada
    adm.get(r.headers['Location'])
    assert '/configuracoes' in adm.get('/lancar?tipo=Entrada').headers['Location']
    with appmod.get_db() as conn:
        conn.execute("UPDATE usuarios SET usuario='jt.tes' WHERE nome='Ana'")
        conn.execute("UPDATE usuarios SET usuario='nacional' WHERE usuario='tesouraria.nacional'")


def test_pastor_tesoureiro_um_so_usuario(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    adm = entrar(app, 'nacional', 'senha-forte-123')
    adm.post('/admin/nova', data={'nome': 'Pequena Esperança', 'usuario_unico': '1', 'tes_nome': 'Pr. Paulo Lima',
                                  'tes_usuario': 'pe.unico', 'tes_senha': 'pastor12345'})
    with appmod.get_db() as conn:
        u = conn.execute("SELECT * FROM usuarios WHERE usuario='pe.unico'").fetchone()
        assert u['papel'] == 'pastor_tesoureiro'
        assert not conn.execute("SELECT 1 FROM usuarios WHERE cong_id=? AND usuario<>'pe.unico'", (u['cong_id'],)).fetchone()
    um = entrar(app, 'pe.unico', 'pastor12345')
    cfg = um.get('/configuracoes').get_data(as_text=True)
    assert 'Pr. Paulo Lima' in cfg and 'Salvar cadastro' in cfg
    ano = date.today().year
    um.post('/configuracoes', data={'acao': 'porcentagens', 'ano': ano})       # salva e já confirma (é o pastor)
    with appmod.get_db() as conn:
        c = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (u['cong_id'], ano)).fetchone()
        assert c['confirmado_em']
    # lança como tesoureiro
    r = um.post('/lancamentos', data={'livro': 'FundoLocal', 'tipo': 'Entrada', 'item': 'Votos', 'valor': '50', 'mes': 'janeiro', 'ano': ano})
    assert r.status_code == 302 and '/configuracoes' not in r.headers['Location']
    assert um.get('/lancar?tipo=Saída').status_code == 200
    # e aparece o olho de senha nas telas
    assert 'senha.js' in um.get('/minha-conta').get_data(as_text=True)


def test_inicio_da_nacional_em_ordem(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    adm = entrar(app, 'nacional', 'senha-forte-123')
    adm.get('/ver/nacional')
    r = adm.get('/inicio')
    assert '/nacional' in r.headers['Location'] and '/nacional/envios' not in r.headers['Location']
    pag = adm.get('/nacional').get_data(as_text=True)
    corpo = pag[pag.index('O trabalho da nacional'):]
    ordem = [corpo.index(t) for t in ('Como o sistema funciona', 'Congregações e usuários', 'Regras e conta nacional',
                                    'Classificação e cartas anuais', 'Envios das congregações (todo mês', 'Histórico de alterações')]
    assert ordem == sorted(ordem)
    assert 'ABRIR UMA CONGREGAÇÃO' in pag


def test_privacidade_isolamento_e_inatividade(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
        vr = conn.execute("SELECT id FROM congregacoes WHERE nome='Vila Ramos/SP'").fetchone()['id']
        t_vr = conn.execute("SELECT id FROM transacoes WHERE cong_id=? AND origem IS NULL ORDER BY id LIMIT 1", (vr,)).fetchone()['id']
        d_vr = conn.execute("SELECT id FROM dizimos WHERE cong_id=? LIMIT 1", (vr,)).fetchone()['id']
        f_vr = conn.execute("SELECT id FROM fechamentos WHERE cong_id=? LIMIT 1", (vr,)).fetchone()['id']
    # sem login: nada aparece, só a tela de entrada e a página de privacidade
    anon = app.test_client()
    for url in ('/', f'/recibo/lancamento/{t_vr}', '/exportar/excel', f'/fechamento/{f_vr}/relatorio', '/nacional'):
        r = anon.get(url)
        assert r.status_code == 302 and '/login' in r.headers['Location'], url
    assert 'Quem vê o quê' in anon.get('/privacidade').get_data(as_text=True)
    # tesoureiro de outra congregação não vê nada de Vila Ramos
    outro = entrar(app, 'pe.unico', 'pastor12345')
    for url in (f'/recibo/lancamento/{t_vr}', f'/recibo/dizimo/{d_vr}', f'/lancamentos/{t_vr}/anexo', f'/fechamento/{f_vr}/relatorio'):
        assert outro.get(url).status_code == 302, url
    assert outro.get(f'/lancamentos/{t_vr}/editar').status_code == 302
    assert 'Vila Ramos' not in outro.get('/lancamentos?ano=2026').get_data(as_text=True)
    assert outro.get('/nacional').status_code in (302, 403)
    # cabeçalhos e saída automática após 30 minutos
    r = outro.get('/')
    assert r.headers['X-Frame-Options'] == 'DENY' and r.headers['Cache-Control'] == 'no-store'
    with outro.session_transaction() as s:
        s['_ultimo'] = s['_ultimo'] - 31 * 60
    r = outro.get('/')
    assert r.status_code == 302 and '/login' in r.headers['Location']
    assert outro.get('/').headers['Location'].endswith('/login') or '/login' in outro.get('/').headers['Location']


def test_nacional_confirma_configuracao(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    adm = entrar(app, 'nacional', 'senha-forte-123')
    r = adm.post('/admin/nova', data={'nome': 'Bispo Teste', 'tes_nome': 'Ana Bispo', 'tes_usuario': 'bt.tes', 'tes_senha': 'tesoureiro123'})
    adm.get(r.headers['Location'])
    assert 'Salvar cadastro' in adm.get('/configuracoes').get_data(as_text=True)
    ano = date.today().year
    adm.post('/configuracoes', data={'acao': 'dados', 'nome_congregacao': 'Bispo Teste', 'nome_pastor': 'Bispo Carlos',
                                     'nome_tesoureiro': 'Ana Bispo', 'ano_atual': ano, 'saldo_ano_anterior': '0'})
    adm.post('/configuracoes', data={'acao': 'porcentagens', 'ano': ano})
    with appmod.get_db() as conn:
        c = conn.execute("SELECT c.* FROM compromissos c JOIN congregacoes g ON g.id=c.cong_id WHERE g.nome='Bispo Teste'").fetchone()
        assert c['confirmado_em']
    assert entrar(app, 'bt.tes', 'tesoureiro123').get('/lancar?tipo=Entrada').status_code == 200


def test_recuperar_admin(app):
    """ADMIN_RESETAR=SIM devolve ao admin a senha de ADMIN_SENHA e limpa o bloqueio."""
    from werkzeug.security import generate_password_hash
    with appmod.get_db() as conn:
        conn.execute("UPDATE usuarios SET senha_hash=? WHERE usuario='nacional'", (generate_password_hash('outra-senha-999'),))
    c = app.test_client()
    for _ in range(5):
        c.post('/login', data={'usuario': 'nacional', 'senha': 'errada'})
    r = c.post('/login', data={'usuario': 'nacional', 'senha': 'senha-forte-123'})
    assert r.status_code == 200  # bloqueado / senha antiga não vale
    os.environ['ADMIN_RESETAR'] = 'SIM'
    try:
        appmod.init_db()
    finally:
        os.environ.pop('ADMIN_RESETAR')
    entrar(app, 'nacional', 'senha-forte-123')


def test_cadastro_um_botao_salva_tudo(app):
    """Um só botão salva nomes e classificação; o tesoureiro já fica liberado para lançar."""
    adm = entrar(app, 'nacional', 'senha-forte-123')
    r = adm.post('/admin/nova', data={'nome': 'Um Botão', 'tes_nome': 'Lia', 'tes_usuario': 'ub.tes', 'tes_senha': 'tesoureiro123'})
    tes = entrar(app, 'ub.tes', 'tesoureiro123')
    ano = date.today().year
    dados = {'acao': 'cadastro', 'ano': ano, 'nome_congregacao': 'Um Botão/SP', 'nome_pastor': 'Pr. Davi',
             'nome_tesoureiro': 'Lia Rocha', 'ano_atual': ano, 'saldo_ano_anterior': '0'}
    dados.update({f'm{i}': '2.000,00' for i in range(12)})
    r = tes.post('/configuracoes', data=dados, follow_redirects=True)
    pag = r.get_data(as_text=True)
    assert 'Cadastro salvo' in pag and 'Pr. Davi' in pag and 'Um Botão/SP' in pag
    assert 'Em qual <b>livro</b>' in tes.get('/lancar?tipo=Saída').get_data(as_text=True)


def test_autocadastro_pastor_e_convite_tesoureiro(app):
    """Pastor cria congregação e acesso com o código; tesoureiro entra pelo link de convite."""
    with appmod.get_db() as conn:
        codigo = appmod._codigo_pastores(conn)
    c = app.test_client()
    r = c.post('/criar-acesso', data={'codigo': 'ERRADO', 'congregacao': 'Nova Vida/SP', 'nome': 'Pr. Elias',
                                       'email': 'elias@ex.com', 'senha': 'pastor12345', 'senha2': 'pastor12345'})
    assert 'Código inválido' in r.get_data(as_text=True)
    r = c.post('/criar-acesso', data={'codigo': codigo, 'congregacao': 'Nova Vida/SP', 'nome': 'Pr. Elias',
                                       'email': 'Elias@Ex.com', 'senha': 'pastor12345', 'senha2': 'pastor12345'})
    assert r.status_code == 302 and '/configuracoes' in r.headers['Location']
    pag = c.get('/configuracoes').get_data(as_text=True)
    assert 'Convidar o tesoureiro' in pag and 'Pr. Elias' in pag
    link = re.search(r'id="link-convite" value="([^"]+)"', pag).group(1)
    token = link.rsplit('/', 1)[1]
    # congregação repetida é recusada
    r = app.test_client().post('/criar-acesso', data={'codigo': codigo, 'congregacao': 'nova vida/sp', 'nome': 'X',
                                                      'email': 'x@ex.com', 'senha': 'pastor12345', 'senha2': 'pastor12345'})
    assert 'já está cadastrada' in r.get_data(as_text=True)
    # tesoureiro pelo convite
    t = app.test_client()
    r = t.post(f'/convite/{token}', data={'nome': 'Marta Silva', 'email': 'marta@ex.com', 'senha': 'tesour12345', 'senha2': 'tesour12345'})
    assert r.status_code == 302
    assert 'Marta Silva' in t.get('/configuracoes').get_data(as_text=True)
    entrar(app, 'elias@ex.com', 'pastor12345')
    entrar(app, 'marta@ex.com', 'tesour12345')
    # link novo invalida o antigo
    c.post('/convite-novo')
    r = app.test_client().get(f'/convite/{token}')
    assert r.status_code == 302 and '/login' in r.headers['Location']


def test_arquivar_libera_nome(app):
    adm = entrar(app, 'nacional', 'senha-forte-123')
    adm.post('/admin/nova', data={'nome': 'Teste Arquivo', 'tes_nome': 'T', 'tes_usuario': 'ta.tes', 'tes_senha': 'tesoureiro123'})
    with appmod.get_db() as conn:
        cid = conn.execute("SELECT id FROM congregacoes WHERE nome='Teste Arquivo'").fetchone()['id']
        codigo = appmod._codigo_pastores(conn)
    adm.post(f'/admin/congregacao/{cid}/arquivar')
    r = app.test_client().post('/login', data={'usuario': 'ta.tes', 'senha': 'tesoureiro123'})
    assert r.status_code == 200   # usuário antigo não entra mais
    r = app.test_client().post('/criar-acesso', data={'codigo': codigo, 'congregacao': 'Teste Arquivo', 'nome': 'Pr. Novo',
                                                      'email': 'novo@ex.com', 'senha': 'pastor12345', 'senha2': 'pastor12345'})
    assert r.status_code == 302   # nome real livre de novo
    r = adm.post('/admin/arquivar-todas', data={'confirmar': 'nao'}, follow_redirects=True)
    assert 'digite ARQUIVAR' in r.get_data(as_text=True)


def test_entrada_dinheiro_e_pix(app):
    """Uma oferta recebida parte em dinheiro e parte em Pix vira dois lançamentos."""
    tes = entrar(app, 'ub.tes', 'tesoureiro123')
    ano = date.today().year
    tes.post('/lancamentos', data={'livro': 'FundoLocal', 'tipo': 'Entrada', 'item': 'Outras Ofertas', 'valor': '300,00',
                                   'forma': 'Dinheiro + Pix', 'valor_pix': '120,00', 'mes': 'janeiro', 'ano': ano})
    with appmod.get_db() as conn:
        rows = conn.execute("SELECT forma, valor FROM transacoes t JOIN congregacoes c ON c.id=t.cong_id "
                            "WHERE c.nome='Um Botão/SP' AND t.item='Outras Ofertas' ORDER BY t.id").fetchall()
    assert [(r['forma'], r['valor']) for r in rows] == [('Dinheiro', 180.0), ('Pix', 120.0)]


def test_acesso_arquivado_explica_o_caminho(app):
    adm = entrar(app, 'nacional', 'senha-forte-123')
    adm.post('/admin/nova', data={'nome': 'Teste Arquivo/SP', 'tes_nome': 'Tes Arq', 'tes_usuario': 'tesarq',
                                  'tes_senha': 'senha-arq-123', 'pas_nome': '', 'pas_usuario': '', 'pas_senha': ''})
    with appmod.get_db() as conn:
        c = conn.execute("SELECT id FROM congregacoes WHERE nome='Teste Arquivo/SP'").fetchone()
    assert c, 'congregação de teste não criada'
    entrar(app, 'tesarq', 'senha-arq-123')
    adm.post(f"/admin/congregacao/{c['id']}/arquivar")
    cli = app.test_client()
    r = cli.post('/login', data={'usuario': 'tesarq', 'senha': 'senha-arq-123'}).get_data(as_text=True)
    assert 'período de teste' in r
    r = cli.post('/login', data={'usuario': 'tesarq', 'senha': 'errada-000'}).get_data(as_text=True)
    assert 'incorretos' in r and 'período de teste' not in r


def test_correcoes_da_equipe(app):
    """Bugs do teste da equipe: dízimo no orçamento, mensal, saldo negativo, rascunho, recibo Dinheiro+Pix, comprovante depois."""
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    tes = entrar(app, 'vr.tesouraria', 'tesoureiro123')
    # orçamento: formato brasileiro, mensal calculado, linhas vazias não guardadas
    tes.post('/orcamento?ano=2027', data={'item[]': ['Dízimo bruto do mês', 'Conta de Luz', 'Internet'],
                                          'tipo[]': ['Entrada', 'Saída', 'Saída'], 'ano[]': ['2027'] * 3,
                                          'orcam_ano[]': ['84.000,00', '', ''], 'orcam_mes[]': ['', '300,00', ''],
                                          'obs[]': ['', '', '']})
    with appmod.get_db() as conn:
        rows = {r['item']: (r['orcam_ano'], r['orcam_mes']) for r in
                conn.execute('SELECT * FROM orcamento WHERE ano=2027').fetchall()}
    assert rows == {'Dízimo bruto do mês': (84000, 7000), 'Conta de Luz': (3600, 300)}
    pag = tes.get('/orcamento?ano=2027').get_data(as_text=True)
    assert 'value="84.000,00"' in pag and 'value="7.000,00"' in pag
    # dízimo conta no realizado
    tes.post('/dizimos', data={'mes': 'março', 'ano': 2027, 'dizimo_bruto': '7.000,00'})
    with appmod.get_db() as conn:
        n = conn.execute("SELECT COUNT(*) AS n FROM dizimos WHERE ano=2027").fetchone()['n']
    assert n == 1, 'dízimo de 2027 não gravou'
    assert 'R$ 7.000,00 / R$ 84.000,00' in tes.get('/orcamento?ano=2027').get_data(as_text=True)
    # saída maior que o saldo: volta ao assistente pedindo confirmação, sem gravar
    base = {'livro': 'Projetos', 'tipo': 'Saída', 'item': 'Mão de Obra', 'valor': '5.000,00', 'mes': 'março', 'ano': 2026,
            'voltar': 'lancar'}
    with appmod.get_db() as conn:
        antes = conn.execute('SELECT COUNT(*) AS n FROM transacoes').fetchone()['n']
    r = tes.post('/lancamentos', data=base)
    assert 'restaurar=1' in r.headers['Location'] and 'negativo=1' in r.headers['Location']
    with appmod.get_db() as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM transacoes').fetchone()['n'] == antes
    assert 'Confirmo' in tes.get(r.headers['Location']).get_data(as_text=True)
    r = tes.post('/lancamentos', data={**base, 'confirmo_negativo': '1'})
    assert 'ultimo=' in r.headers['Location']
    tid = int(r.headers['Location'].split('ultimo=')[1])
    # erro de digitação volta ao assistente (não perde o que foi digitado)
    r = tes.post('/lancamentos', data={**base, 'valor': 'abc'})
    assert '/lancar' in r.headers['Location'] and 'restaurar=1' in r.headers['Location']
    # comprovante depois: aparece nas pendências e anexa
    assert 'sem comprovante' in tes.get('/?ano=2026').get_data(as_text=True)
    assert 'Anexar' in tes.get('/lancamentos?ano=2026&sem_comprovante=1').get_data(as_text=True)
    tes.post(f'/lancamentos/{tid}/anexo', data={'voltar': 'pendentes', 'anexo': (io.BytesIO(PDF), 'nf.pdf', 'application/pdf')},
             content_type='multipart/form-data')
    with appmod.get_db() as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM anexos WHERE transacao_id=?', (tid,)).fetchone()['n'] == 1
    # Dinheiro + Pix: um recibo só, pelo total
    r = tes.post('/lancamentos', data={'livro': 'Projetos', 'tipo': 'Entrada', 'item': 'Atividades - Cantina', 'valor': '320,00',
                                       'forma': 'Dinheiro + Pix', 'valor_pix': '120,00', 'mes': 'março', 'ano': 2026,
                                       'voltar': 'lancar'})
    tid = int(r.headers['Location'].split('ultimo=')[1])
    with appmod.get_db() as conn:
        partes = conn.execute('SELECT * FROM transacoes WHERE lote=? ORDER BY id', (tid,)).fetchall()
    assert [p['valor'] for p in partes] == [200.0, 120.0]
    for p in partes:
        rec = tes.get(f"/recibo/lancamento/{p['id']}").get_data(as_text=True)
        assert 'R$ 320,00' in rec and 'trezentos e vinte reais' in rec
    # início separa o dinheiro da congregação do que vai para a nacional
    assert 'Disponível da congregação' in tes.get('/?ano=2026').get_data(as_text=True)


def test_itens_repetidos_unificados(app):
    with appmod.get_db() as conn:
        cid = conn.execute("SELECT id FROM congregacoes WHERE nome='Vila Ramos/SP'").fetchone()['id']
        for item, livro, tipo in [('Vários', 'FundoLocal', 'Saída'), ('Votos', 'Projetos', 'Entrada'), ('Votos', 'FundoLocal', 'Entrada')]:
            conn.execute("INSERT INTO transacoes (cong_id,livro,tipo,item,valor,mes,ano) VALUES (?,?,?,?,10,'janeiro',2030)",
                         (cid, livro, tipo, item))
        for item, v in [('Artigos de Papelaria', 100), ('Materiais de Escritório', 50)]:
            conn.execute("INSERT INTO orcamento (cong_id,item,tipo,orcam_ano,orcam_mes,ano) VALUES (?,?,'Saída',?,0,2030)", (cid, item, v))
    appmod.init_db()
    with appmod.get_db() as conn:
        itens = sorted((r['livro'], r['item']) for r in conn.execute('SELECT livro, item FROM transacoes WHERE ano=2030').fetchall())
        orc = [(r['item'], r['orcam_ano']) for r in conn.execute('SELECT * FROM orcamento WHERE ano=2030').fetchall()]
    assert itens == [('FundoLocal', 'Outras Despesas'), ('FundoLocal', 'Votos'), ('Projetos', 'Votos para Projetos')]
    assert orc == [('Papelaria e Escritório', 150)]
    todos = [i for lv in appmod.CATEGORIAS.values() for t in lv.values() for i in t]
    assert 'Serviços Públicos (água, luz)' not in todos and 'Conta de Água' in todos and 'Conta de Luz' in todos


def test_validacoes_da_equipe(app):
    """Valor mínimo, formato ambíguo, datas impossíveis, ano inválido na URL e busca sem acento."""
    import pytest
    from app import parse_valor, validar_data
    assert parse_valor('1.234,56') == 1234.56 and parse_valor('1234,5') == 1234.5 and parse_valor('85.50') == 85.5
    assert parse_valor('1.500') == 1500
    for ruim in ('1,234.56', '0,001', 'abc', '-5', '1.23.4'):
        with pytest.raises(ValueError):
            parse_valor(ruim, minimo=0.01)
    for ruim in ('0', '0,00'):
        with pytest.raises(ValueError):
            parse_valor(ruim, minimo=0.01)
    for ruim in ('31/02/2026', '99/99/9999', '14/11/2099'):
        with pytest.raises(ValueError):
            validar_data(ruim, 2026, 'novembro')
    assert validar_data('5/11/2026', 2026, 'novembro')[0] == '05/11/2026'
    assert validar_data('10/10/2026', 2026, 'novembro')[1]   # outro mês: aviso
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    tes = entrar(app, 'vr.tesouraria', 'tesoureiro123')
    with appmod.get_db() as conn:
        antes = conn.execute('SELECT COUNT(*) AS n FROM transacoes').fetchone()['n']
    base = {'livro': 'Projetos', 'tipo': 'Entrada', 'item': 'Brechó', 'mes': 'março', 'ano': 2026, 'voltar': 'lancar'}
    for valor, data in (('0,00', ''), ('0,001', ''), ('1,234.56', ''), ('10,00', '31/02/2026'), ('10,00', '14/11/2099')):
        tes.post('/lancamentos', data={**base, 'valor': valor, 'data_registro': data})
    with appmod.get_db() as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM transacoes').fetchone()['n'] == antes
    # ano inválido na URL não derruba a página
    for url in ('/relatorio?ano=abc', '/lancamentos?ano=abc', '/?ano=99999&mes=xx', '/balanco?ano=abc&mes=zz',
                '/orcamento?ano=abc', '/dizimos?ano=abc', '/livro-do-mes?ano=abc&mes=13'):
        assert tes.get(url).status_code == 200, url
    # busca sem diferenciar maiúscula/acento, em item, pessoa e observação; totais seguem a busca
    tes.post('/lancamentos', data={'livro': 'FundoLocal', 'tipo': 'Saída', 'item': 'Conta de Luz', 'valor': '77,00',
                                   'mes': 'março', 'ano': 2026, 'pessoa': 'Énel Distribuição', 'confirmo_negativo': '1'})
    for termo in ('luz', 'LUZ', 'enel', 'distribuicao'):
        pag = tes.get(f'/relatorio?ano=2026&item={termo}').get_data(as_text=True)
        assert 'R$ 77,00' in pag, termo
    pag = tes.get('/relatorio?ano=2026&item=enel').get_data(as_text=True)
    assert 'Brechó' not in pag


def test_valor_minimo_cinco_centavos(app):
    with appmod.get_db() as conn:
        conn.execute('DELETE FROM login_falhas')
    tes = entrar(app, 'vr.tesouraria', 'tesoureiro123')
    def conta():
        with appmod.get_db() as conn:
            return conn.execute('SELECT COUNT(*) AS n FROM transacoes').fetchone()['n']
    base = {'livro': 'FundoLocal', 'tipo': 'Entrada', 'mes': 'março', 'ano': 2026}
    n = conta()
    tes.post('/lancamentos', data={**base, 'item': 'Oferta de Música', 'valor': '0,04'})
    assert conta() == n
    tes.post('/lancamentos', data={**base, 'item': 'Oferta de Música', 'valor': '0,05'})
    assert conta() == n + 1
    tes.post('/lancamentos', data={**base, 'item': 'Rendimentos Bancários', 'valor': '0,02'})
    assert conta() == n + 2


def test_forma_no_recibo():
    import app as A
    assert A.forma_recibo('dinheiro R$ 25,00 + pix R$ 75,00') == 'Dinheiro R$ 25,00 + PIX R$ 75,00'
    assert A.forma_recibo('Pix') == 'PIX'
    assert A.forma_recibo('Transferência') == 'Transferência'
    assert A.forma_recibo('') == ''


def test_fundo_investimento_so_em_outubro():
    import regras as R
    reg = {'salario_minimo': 1621.0, 'pct_dizimo_dizimos': 0.10, 'pct_nivelacao': 0.05, 'pct_betel': 0.04,
           'min_invest_formada': 500.0, 'mes_investimento': 10}
    comp = {'categoria': 'formada', 'nivelacao': 1, 'betel': 1, 'fundo_local_pct': 3}
    aviso = lambda mes: any('investimento' in a for a in R.fechar_mes(5000, comp, {}, reg, mes)['avisos'])
    assert not aviso(5)
    assert aviso(10)


def test_lembretes_semestrais():
    import regras as R
    assert R.lembretes_semestrais(3, {}) == []
    assert 'Dorcas e Conquistadores' in R.lembretes_semestrais(5, {})[0]
    l = R.lembretes_semestrais(6, {'dorcas': True})
    assert 'Conquistadores' in l[0] and 'Dorcas' not in l[0]
    assert 'último mês' in R.lembretes_semestrais(7, {'dorcas': True})[0]
    assert R.lembretes_semestrais(12, {'dorcas': True, 'conquistadores': True}) == []
    assert 'fim de ano' in R.lembretes_semestrais(11, {})[0]


def test_pagina_inexistente_volta_ao_inicio(app):
    client = app.test_client()
    r = client.get('/pagina-que-nao-existe')
    assert r.status_code == 302 and '/login' in r.headers['Location']
    assert client.get('/static/nao-existe.js').status_code == 404
    with client.session_transaction() as s:
        s['user_id'] = 1
    r = client.get('/nao-existe')
    assert r.status_code == 302 and r.headers['Location'].endswith('/inicio')


def test_dinheiro_em_decimal():
    import regras as R
    import app as A
    # 10% de 1.234,55 = 123,455 -> 123,46 (meio para cima, sem erro de float)
    reg = {'pct_dizimo_dizimos': 0.10, 'pct_nivelacao': 0.05, 'pct_betel': 0.04}
    liq = R.liquidar_dizimo(1234.55, {'nivelacao': 0, 'betel': 0, 'fundo_local_pct': 0}, reg)
    assert liq['dd'] == 123.46 and liq['liquido'] == 1111.09
    assert R.soma([0.1] * 10) == 1.0 and R.soma([1234567.89, 0.01]) == 1234567.9
    assert A.parse_valor('9.999.999,99') == 9999999.99 and A.parse_valor('1.234.567,89') == 1234567.89
    assert A.fmt_brl(9999999.99) == 'R$ 9.999.999,99' and A.fmt_brl(-3672.19) == 'R$ -3.672,19'


def test_minimos_para_todas():
    import regras as R
    reg = {'fator_formacao': 1 / 3, 'fator_nivelacao': 1.25, 'pct_dizimo_dizimos': 0.10}
    c = R.carta_anual([244.0] * 12, 1621, reg)          # congregação pequena (como Sorocaba)
    assert c['betel'] is True and c['fundo_local_pct'] == 1
    assert R.carta_anual([3700.0] * 12, 1621, reg)['fundo_local_pct'] == 2   # (3700 − 370) / 1621 = 2,05 SM


def test_escada_2027_planilha():
    """Modelo 2027: escada 10/15/20/30/35 por faixas de SM sobre a média do ano anterior vira um % fixo do ano."""
    reg = {k: v for k, v, _ in R.REGRAS_PADRAO}
    e = R.escada(8957.64, 1621, reg)
    assert (e['dd'], e['niv'], e['escada']) == (405.25, 1552.59, 1957.84)
    vr = R.carta_anual([8957.64] * 12, 1621, reg, nivelacao_hoje=True)
    assert vr['pct_nacional'] == 21.9 and not vr['travada'] and vr['fundo_local_pct'] == 4
    # sem trava (padrão): Ceilândia paga o que a escada dá, 12,6%
    ce = R.carta_anual([3280.60] * 12, 1621, reg, nivelacao_hoje=True)
    assert ce['pct_nacional'] == 12.6 and not ce['travada']
    # com a trava ligada em Regras, ficaria nos 15% de hoje
    ct = R.carta_anual([3280.60] * 12, 1621, dict(reg, escada_trava=1), nivelacao_hoje=True)
    assert ct['pct_nacional'] == 15.0 and ct['travada']
    # Sorocaba paga 10% hoje (sem nivelação na carta): sobe para 11,4%
    so = R.carta_anual([2255.10] * 12, 1621, reg, nivelacao_hoje=False)
    assert so['pct_nacional'] == 11.4
    # congregação nova: 10%
    assert R.carta_anual([0] * 12, 1621, reg)['pct_nacional'] == 10.0
    # sem as regras da escada (anos até 2026), nada muda
    reg26 = {k: v for k, v, vig in R.REGRAS_PADRAO if vig < '2027'}
    assert R.carta_anual([8957.64] * 12, 1621, reg26)['pct_nacional'] is None
    # fechamento do mês: % fixo sobre a entrada do mês (outubro de Vila Ramos)
    comp = dict(vr, salario_minimo=1621)
    l = R.liquidar_dizimo(15394.60, comp, reg)
    assert (l['dd'], l['niv']) == (1539.46, 1831.96)
    assert round(l['dd'] + l['niv'] + l['betel'] + l['fundo_local'] + l['liquido'], 2) == 15394.60
    # teto mensal de 10 SM: o excedente se divide 50% Nacional, 20% caixa, 30% pastor
    x = R.liquidar_dizimo(108105, comp, reg)
    assert x['teto'] == 16210 and x['exc_nacional'] == 45947.50 and x['exc_caixa'] == 18379.00
    assert round(x['dd'] + x['niv'] + x['exc_nacional'] + x['betel'] + x['fundo_local'] + x['liquido'], 2) == 108105
    # carta da escada (estimativa): mesma regra
    c = R.carta_escada([8957.64] * 12, 1621, reg26, reg, nivelacao_hoje=True)
    assert c['pct_nacional'] == 21.9 and c['paga'] == round(8957.64 * 0.219, 2)


def test_importar_medias_planilha(app):
    adm = entrar(app, 'nacional', 'senha-forte-123')
    with appmod.get_db() as conn:
        conn.execute("INSERT INTO congregacoes (nome) VALUES ('Ceilândia')")
        cid = conn.execute("SELECT id FROM congregacoes WHERE nome='Ceilândia'").fetchone()['id']
    lista = 'Brasília (Ceilândia); 3.280,60\nLondrina; nova\nCidade Inexistente; 1000'
    r = adm.post('/nacional/cartas', data={'ano': 2027, 'acao': 'importar', 'lista': lista}, follow_redirects=True)
    html = r.get_data(as_text=True)
    assert 'Lista guardada: 3' in html and 'planilha' in html and 'Londrina' in html
    adm.post('/nacional/cartas', data={'ano': 2027, 'acao': 'emitir', 'cong_id': cid})
    with appmod.get_db() as conn:
        c = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=2027', (cid,)).fetchone()
    assert c['pct_nacional'] == 12.6 and abs(c['media'] - 3280.60) < 0.01 and 'planilha' in c['observacao']


def test_teto_acumulado_no_ano():
    reg = {k: v for k, v, _ in R.REGRAS_PADRAO}
    comp = {'pct_nacional': 21.9, 'fundo_local_pct': 4, 'betel': True, 'salario_minimo': 1621}
    # meses baixos antes: um mês de 20 mil não passa do teto acumulado (3 × 16.210 = 48.630)
    a = R.liquidar_dizimo(20000, dict(comp, historico=[9000, 9000]), reg)
    assert a['excedente'] == 0
    # mês extraordinário: acumulado 9.000 + 108.105 contra 2 × 16.210 -> excedente 84.685
    b = R.liquidar_dizimo(108105, dict(comp, historico=[9000]), reg)
    assert b['excedente'] == 84685.00 and b['exc_nacional'] == 42342.50
    # o excedente já tratado não conta de novo no mês seguinte
    c = R.liquidar_dizimo(9000, dict(comp, historico=[9000, 108105]), reg)
    assert c['excedente'] == 0
    # sem histórico (cálculo avulso) vale o teto do mês
    assert R.liquidar_dizimo(20000, comp, reg)['excedente'] == 3790.00


def test_teto_mensal_e_avisos():
    reg = {k: v for k, v, _ in R.REGRAS_PADRAO}
    comp = {'categoria': 'formada', 'nivelacao': True, 'pct_nacional': 11.4, 'fundo_local_pct': 1, 'betel': True,
            'salario_minimo': 1621, 'media': 2255.10}
    c = R.fechar_mes(102255.10, comp, {}, reg, 3)
    l = c['liquidacao']
    assert l['excedente'] == 86045.10 and l['exc_nacional'] == 43022.55 and l['exc_caixa'] == 17209.02
    assert any('dobro da média' in a for a in c['avisos']) and any('teto do pastor' in a for a in c['avisos'])
    n = R.fechar_mes(2255.10, comp, {}, reg, 3)
    assert n['liquidacao']['excedente'] == 0 and not any('dobro' in a for a in n['avisos'])


def test_pastor_auxiliar(app):
    reg = {k: v for k, v, _ in R.REGRAS_PADRAO}
    comp = R.compromisso_auxiliar('Vila Ramos')
    l = R.liquidar_dizimo(2000, comp, reg)
    assert (l['dd'], l['niv'], l['betel'], l['fundo_local'], l['liquido']) == (0, 0, 80.0, 0, 1920.0)
    assert not R.fechar_mes(2000, comp, {}, reg, 3)['avisos']
    assert R.lista_compromissos(comp)[0] == ('Associação de Pastores Betel', '4% da ajuda recebida')
    adm = entrar(app, 'nacional', 'senha-forte-123')
    with appmod.get_db() as conn:
        conn.execute("INSERT INTO congregacoes (nome) VALUES ('Vila Ramos 2 aux')")
        aux = conn.execute("SELECT id FROM congregacoes WHERE nome='Vila Ramos 2 aux'").fetchone()['id']
        tit = conn.execute("SELECT id FROM congregacoes WHERE id<>? ORDER BY id LIMIT 1", (aux,)).fetchone()['id']
    adm.post('/nacional/cartas', data={'ano': 2027, 'acao': 'manual', 'cong_id': aux, 'vinculo': tit, 'categoria': 'formada',
                                       'fundo_local_pct': 1, 'nivelacao': '0', 'betel': '1', 'media': '0', 'meses': 0})
    with appmod.get_db() as conn:
        c = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=2027', (aux,)).fetchone()
    assert c['categoria'] == 'auxiliar' and c['pct_nacional'] is None
    html = adm.get(f'/nacional/carta/{aux}/2027').get_data(as_text=True)
    assert 'PASTOR AUXILIAR' in html and 'Betel' in html
    assert f'/nacional/escada/{aux}/2027' not in adm.get('/nacional/escada?ano=2027').get_data(as_text=True)


def test_tesouraria_regional(app):
    adm = entrar(app, 'nacional', 'senha-forte-123')
    assert adm.get('/nacional/regional?ano=2027').status_code == 200
    with appmod.get_db() as conn:
        nome = conn.execute('SELECT nome FROM congregacoes WHERE ativo=1 ORDER BY id LIMIT 1').fetchone()['nome']
    orc = 'E; 1; Dízimos; Dízimos das congregações; 69471,25; 64000,00; dd\nE; 5; Ofertas; Oferta missionária; 70531,38; 63500,00\n' \
          'S; 2; Sustento; Ajuda eclesiástica; 0; 61512,00; ajuda\nS; 7; Administração; Gastos administrativos; 2040; 1500\nlinha ruim'
    sus = f'{nome}; 450; 1200,00; ; 3\nObra de Teste Nova; 0; 500; 500; 7'
    r = adm.post('/nacional/regional/importar', data={'ano': 2027, 'orcamento': orc, 'sustento': sus, 'saldo_ini': '15000,00'})
    assert r.status_code == 302
    d = adm.get('/nacional/regional/dados?ano=2027').get_json()
    assert len(d['lin']) == 4 and d['lin'][0]['auto'] == 'dd' and d['saldo_ini'] == 15000
    assert d['extras'] == ['Obra de Teste Nova'] and d['cg']['x:Obra de Teste Nova']['ini'] == 7
    assert any(v.get('al') == 1200 and v.get('ini') == 3 for k, v in d['cg'].items() if k.startswith('c'))
    html = adm.get('/nacional/regional?ano=2027').get_data(as_text=True)
    assert 'Obra de Teste Nova' in html and 'Tesouraria Regional 2027' in html
    # editar: linha calculada não aceita valor; linha comum aceita
    assert adm.post('/nacional/regional/salvar', json={'ano': 2027, 'campo': 'lin', 'chave': 0, 'valor': 1}).status_code == 400
    d = adm.post('/nacional/regional/salvar', json={'ano': 2027, 'campo': 'lin', 'chave': 3, 'valor': 1800}).get_json()
    assert d['lin'][3]['v'] == 1800
    d = adm.post('/nacional/regional/salvar', json={'ano': 2027, 'campo': 'cg', 'chave': 'x:Obra de Teste Nova', 'f': 'ini', 'valor': 15}).get_json()
    assert d['cg']['x:Obra de Teste Nova']['ini'] == 12
    d = adm.post('/nacional/regional/salvar', json={'ano': 2027, 'campo': 'base', 'valor': 'liquido'}).get_json()
    assert d['base'] == 'liquido'
    # tesoureiro de congregação não vê
    anon = app.test_client()
    assert anon.get('/nacional/regional').status_code in (302, 403)
    with appmod.get_db() as conn:
        conn.execute("DELETE FROM config_nacional WHERE key='regional_2027'")
