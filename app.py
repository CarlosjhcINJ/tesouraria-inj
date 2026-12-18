"""
Tesouraria INJ — Sistema de Gestão Financeira Multi-Congregação
Igreja do Nome de Jesus

Perfis:
  tesoureiro  — lança, fecha o mês, anexa comprovantes (uma congregação)
  pastor      — consulta, aprova o fechamento, reabre mês, confirma a carta anual
  admin       — Tesouraria Nacional: congregações, usuários, regras, cartas, envios
  supervisor  — consulta os envios de todas as congregações, sem editar
"""
from flask import (Flask, render_template, request, redirect, url_for,
                   jsonify, flash, send_file, session, abort, g)
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from datetime import datetime, date, timedelta, timezone
import os, io, re, json, hashlib, hmac, secrets, time, unicodedata

# Horário de Brasília para datas, recibos e livros (o servidor roda em UTC).
# "<-03>3" é o fuso fixo de -3h; não depende dos arquivos de fuso do servidor (o Brasil não tem horário de verão desde 2019).
os.environ['TZ'] = os.environ.get('APP_TZ', '<-03>3')
try:
    time.tzset()
except AttributeError:   # Windows
    pass

import db
import regras as R
from regras import MESES

app = Flask(__name__)
from werkzeug.middleware.proxy_fix import ProxyFix  # noqa: E402
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)   # links completos em https atrás do Render
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE', '1' if db.IS_PG else '0') == '1',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    MAX_CONTENT_LENGTH=6 * 1024 * 1024,
)

ANOS = list(range(2020, 2035))
MAX_ANEXO = 5 * 1024 * 1024
MAX_PDF = 2 * 1024 * 1024
TIPOS_ANEXO = {'application/pdf', 'image/jpeg', 'image/png', 'image/webp'}

LIVROS = ['FundoLocal', 'Projetos', 'Envios', 'LiqDízimos']
LIVROS_LABELS = {
    'FundoLocal': 'Caixa local',
    'Projetos': 'Projetos',
    'Envios': 'Envios / Missões',
    'LiqDízimos': 'Liquidação de Dízimos',
}

def _orc_grupos():
    """Itens do orçamento por livro, com os mesmos nomes que os lançamentos e o fechamento usam."""
    vistos = {'Entrada': set(), 'Saída': set()}

    def g(tipo, titulo, itens):
        its = [i for i in itens if i not in vistos[tipo]]
        vistos[tipo].update(its)
        return (titulo, its)
    envios_nac = ['Envio: ' + rot for _, rot, _ in R.LINHAS_NACIONAL + R.LINHAS_DISTRITAL]
    return {
        'Entrada': [g('Entrada', 'Dízimos', ['Dízimo bruto do mês']),
                    g('Entrada', 'Caixa local', CATEGORIAS['FundoLocal']['Entrada']),
                    g('Entrada', 'Projetos', CATEGORIAS['Projetos']['Entrada']),
                    g('Entrada', 'Envios (ofertas que vão para a nacional)', CATEGORIAS['Envios']['Entrada'])],
        'Saída': [g('Saída', 'Liquidação dos dízimos (automático)', ['Envio Dízimo dos Dízimos 10%', 'Envio Nivelação 5%',
                                                                     'Envio Betel 4%', 'Sustento pastoral']),
                  g('Saída', 'Envios à nacional e à região (automático no fechamento)', envios_nac),
                  g('Saída', 'Caixa local', CATEGORIAS['FundoLocal']['Saída']),
                  g('Saída', 'Projetos', CATEGORIAS['Projetos']['Saída'])],
    }



LIVRO_NOME = {'FundoLocal': 'Caixa local', 'Projetos': 'Projetos', 'Envios': 'Envios / Missões',
              'LiqDízimos': 'Liquidação de Dízimos'}
FORMAS = ['Dinheiro', 'Pix', 'Banco']

CATEGORIAS = {
    'FundoLocal': {
        'Entrada': sorted([
            'Comitê de Família', 'Contribuição do pastor para projetos',
            'Contribuição de irmão para pastor (assembleia)', 'Marcha missionária',
            'Of. Ação de Graças', 'Of. Cultos de Quinta', 'Of. Cultos de Terça',
            'Of. Cultos Especiais', 'Of. Cultos de Sábado', 'Of. Domingo à Noite',
            'Of. Domingo E.B.D.', 'Of. na Refam', 'Of. Social (Casos Especiais)',
            'Oferta de Cavalheiros', 'Oferta de Música', 'Oferta de Obra Social',
            'Outras Ofertas', 'Parceiros Missionários', 'Voto do Talento',
            'Votos', 'Oferta das Crianças', 'Doações', 'Rendimentos Bancários',
        ]),
        'Saída': sorted([
            'Aluguel de Casa Pastoral', 'Aluguel de Caçamba',
            'Aluguel de Máquina de Construção', 'Aluguel do Salão', 'Atividades Legais',
            'Ajuda ao Pastor Auxiliar', 'Completar uma Oferta',
            'Compra de Instrumentos', 'Compra de Materiais de Construção',
            'Compra de Som', 'Botijão de Gás',
            'Construção e Reforma', 'Documentação e Escrituras', 'Evangelismo',
            'Eventos e Alimentação', 'Manutenção da Cozinha',
            'Manutenção de Equipamento', 'Manutenção do Prédio',
            'Manutenção de Som', 'Papelaria e Escritório',
            'Obra Social', 'Outras Compras para o Templo',
            'Outras Despesas', 'Pagamento de Parcela', 'Internet', 'Mão de Obra',
            'Produtos de Limpeza', 'Projetos da Diretoria Local',
            'Trabalho com Crianças', 'Trabalho com Damas',
            'Trabalho com Jovens', 'Transporte Urbano', 'Viagens', 'Viagem para Assembleia',
            'Conta de Água', 'Conta de Luz', 'Telefone', 'Tarifas Bancárias', 'IPTU da Igreja',
            'Ajuda ao Departamento (EBI)', 'Visitas Pastorais', 'Poupança para Assembleia de Pastores',
            'Transferência para o Fundo de Construção',
        ]),
    },
    'Projetos': {
        'Entrada': sorted([
            'Atividades - Cantina', 'Brechó', 'Eventos', 'Fundo de Transporte',
            'Outras Entradas de Projetos', 'Vendas', 'Votos para Projetos', 'Votos para Construção',
        ]),
        'Saída': sorted([
            'Aluguel de Caçamba', 'Aluguel de Máquina de Construção',
            'Compra de Instrumentos', 'Compra de Materiais de Construção',
            'Compra de Som', 'Manutenção do Prédio', 'Manutenção de Som',
            'Outras Compras para o Templo', 'Outras Saídas de Projetos',
            'Pagamento de Parcela', 'Mão de Obra', 'Produtos de Limpeza', 'Eventos e Alimentação',
        ]),
    },
    'Envios': {
        'Entrada': R.ITENS_ENVIO,
        'Saída': ['Outros Envios'],
    },
    'LiqDízimos': {
        'Entrada': ['Outros Dízimos'],
        'Saída': ['Outros Dízimos'],
    },
}

ORC_GRUPOS = _orc_grupos()

PAPEIS = {'tesoureiro': 'Tesoureiro(a)', 'pastor': 'Pastor', 'pastor_tesoureiro': 'Pastor e tesoureiro (um só usuário)',
          'admin': 'Tesouraria Nacional',
          'supervisor': 'Supervisor (consulta)'}
STATUS_FECH = {
    'fechado': ('Aguardando aprovação do pastor', 'warning'),
    'aprovado': ('Aguardando comprovante', 'info'),
    'enviado': ('Enviado · mês travado', 'primary'),
    'recebido': ('Aprovado pela nacional', 'success'),
}

# ═════════════════════════════════════════════
#  BANCO DE DADOS
# ═════════════════════════════════════════════
def get_db():
    return db.connect()


def _cols(conn, table):
    if db.IS_PG:
        rows = conn.execute("SELECT column_name AS c FROM information_schema.columns WHERE table_name = ?",
                            (table,)).fetchall()
        return {r['c'] for r in rows}
    return {r['name'] for r in conn.execute(f'PRAGMA table_info({table})').fetchall()}


def _add_col(conn, table, col, ddl):
    if col not in _cols(conn, table):
        conn.execute(f'ALTER TABLE {table} ADD COLUMN {col} {ddl}')


def init_db():
    conn = get_db()
    if db.IS_PG:
        # O gunicorn sobe 2 processos ao mesmo tempo: só um migra o banco por vez (o outro espera)
        conn.execute('SELECT pg_advisory_xact_lock(727001)')
    PK, BLOB, MONEY = db.PK, db.BLOB, db.MONEY
    stmts = [
        f'''CREATE TABLE IF NOT EXISTS congregacoes (
            id {PK}, nome TEXT NOT NULL, ativo INTEGER DEFAULT 1,
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''',
        f'''CREATE TABLE IF NOT EXISTS usuarios (
            id {PK}, cong_id INTEGER REFERENCES congregacoes(id),
            nome TEXT NOT NULL, usuario TEXT NOT NULL UNIQUE, senha_hash TEXT NOT NULL,
            papel TEXT NOT NULL, ativo INTEGER DEFAULT 1,
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''',
        '''CREATE TABLE IF NOT EXISTS config (
            cong_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT,
            PRIMARY KEY (cong_id, key))''',
        '''CREATE TABLE IF NOT EXISTS config_nacional (key TEXT PRIMARY KEY, value TEXT)''',
        f'''CREATE TABLE IF NOT EXISTS transacoes (
            id {PK}, cong_id INTEGER NOT NULL, livro TEXT NOT NULL, tipo TEXT NOT NULL,
            item TEXT NOT NULL, valor {MONEY} NOT NULL, mes TEXT NOT NULL, ano INTEGER NOT NULL,
            data_registro TEXT, obs TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''',
        f'''CREATE TABLE IF NOT EXISTS orcamento (
            id {PK}, cong_id INTEGER NOT NULL, item TEXT NOT NULL, tipo TEXT NOT NULL,
            orcam_ano {MONEY} DEFAULT 0, orcam_mes {MONEY} DEFAULT 0, observacao TEXT, ano INTEGER NOT NULL,
            UNIQUE(cong_id, item, tipo, ano))''',
        f'''CREATE TABLE IF NOT EXISTS dizimos (
            id {PK}, cong_id INTEGER NOT NULL, dizimo_bruto {MONEY} NOT NULL,
            pct_nacional REAL DEFAULT 0, pct_fundo_local REAL DEFAULT 0,
            valor_nacional {MONEY}, valor_fundo_local {MONEY}, valor_liquido {MONEY},
            mes TEXT NOT NULL, ano INTEGER NOT NULL, data_registro TEXT, obs TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''',
        '''CREATE TABLE IF NOT EXISTS regras (
            chave TEXT NOT NULL, valor REAL NOT NULL, vigencia TEXT NOT NULL,
            criado_por INTEGER, criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (chave, vigencia))''',
        f'''CREATE TABLE IF NOT EXISTS compromissos (
            id {PK}, cong_id INTEGER NOT NULL, ano INTEGER NOT NULL, categoria TEXT NOT NULL,
            nivelacao INTEGER NOT NULL DEFAULT 0, fundo_local_pct INTEGER NOT NULL DEFAULT 0,
            betel INTEGER NOT NULL DEFAULT 0, media {MONEY} DEFAULT 0, meses INTEGER DEFAULT 0,
            salario_minimo {MONEY} DEFAULT 0, observacao TEXT,
            emitido_por INTEGER, emitido_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            confirmado_por INTEGER, confirmado_em TIMESTAMP,
            UNIQUE(cong_id, ano))''',
        f'''CREATE TABLE IF NOT EXISTS fechamentos (
            id {PK}, cong_id INTEGER NOT NULL, ano INTEGER NOT NULL, mes INTEGER NOT NULL,
            status TEXT NOT NULL, calculo TEXT NOT NULL, total {MONEY} NOT NULL,
            fechado_por INTEGER, fechado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            aprovado_por INTEGER, aprovado_em TIMESTAMP,
            comprovante_valor {MONEY}, comprovante_data TEXT,
            comprovante_arquivo {BLOB}, comprovante_nome TEXT, comprovante_tipo TEXT,
            enviado_por INTEGER, enviado_em TIMESTAMP,
            recebido_por INTEGER, recebido_em TIMESTAMP,
            UNIQUE(cong_id, ano, mes))''',
        f'''CREATE TABLE IF NOT EXISTS anexos (
            id {PK}, transacao_id INTEGER NOT NULL, nome TEXT, tipo TEXT, dados {BLOB},
            criado_em TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''',
        f'''CREATE TABLE IF NOT EXISTS auditoria (
            id {PK}, quando TIMESTAMP DEFAULT CURRENT_TIMESTAMP, usuario_id INTEGER,
            usuario_nome TEXT, cong_id INTEGER, acao TEXT NOT NULL, detalhe TEXT,
            antes TEXT, depois TEXT)''',
        f'''CREATE TABLE IF NOT EXISTS login_falhas (
            id {PK}, chave TEXT NOT NULL, quando TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''',
    ]
    if db.IS_PG:
        # No Postgres, REAL tem só ~7 dígitos; o que não é dinheiro (percentuais, regras) fica em dupla precisão.
        stmts = [st.replace(' REAL', ' DOUBLE PRECISION') for st in stmts]
    for s in stmts:
        conn.execute(s)

    # Bancos já criados: dinheiro passa para NUMERIC(14,2) (exato); percentuais e regras para dupla precisão
    if db.IS_PG:
        for r in conn.execute("SELECT table_name AS t, column_name AS c, data_type AS tipo FROM information_schema.columns "
                              "WHERE table_schema = current_schema() AND data_type IN ('real', 'double precision')").fetchall():
            if (r['t'], r['c']) in COLUNAS_DINHEIRO:
                conn.execute(f"ALTER TABLE {r['t']} ALTER COLUMN {r['c']} TYPE NUMERIC(14,2) USING ROUND({r['c']}::numeric, 2)")
            elif r['tipo'] == 'real':
                conn.execute(f"ALTER TABLE {r['t']} ALTER COLUMN {r['c']} TYPE DOUBLE PRECISION")

    # Norma de sempre (o sistema estava errado): Betel 4% é a contribuição do pastor para pertencer à Betel,
    # obrigatória para todos; fundo local começa em 1% para todas. Corrige uma vez as cartas já emitidas.
    # 28/11/2026: escada sem trava — quem recebe mais dá mais, quem recebe menos dá menos (2 Co 8:12-15).
    if not conn.execute("SELECT 1 FROM config_nacional WHERE key='mig_sem_trava_2026_11'").fetchone():
        conn.execute("UPDATE regras SET valor=0 WHERE chave='escada_trava' AND vigencia='2027-01-01'")
        conn.execute("INSERT INTO config_nacional (key, value) VALUES ('mig_sem_trava_2026_11', '1')")
    if not conn.execute("SELECT 1 FROM config_nacional WHERE key='mig_minimos_2026_11'").fetchone():
        conn.execute("UPDATE compromissos SET betel=1")
        conn.execute("UPDATE compromissos SET fundo_local_pct=1 WHERE fundo_local_pct < 1")
        conn.execute("INSERT INTO config_nacional (key, value) VALUES ('mig_minimos_2026_11', '1')")

    # Colunas novas em bancos antigos
    _add_col(conn, 'congregacoes', 'vinculo_id', 'INTEGER')   # pastor auxiliar: id da congregação do pastor titular
    _add_col(conn, 'dizimos', 'deposito', 'TEXT')   # onde o dízimo entrou: congregacao | dinheiro | pastor
    _add_col(conn, 'compromissos', 'pct_nacional', 'DOUBLE PRECISION' if db.IS_PG else 'REAL')   # escada 2027: % fixo do ano
    _add_col(conn, 'transacoes', 'origem', 'TEXT')
    _add_col(conn, 'transacoes', 'transferencia', 'INTEGER DEFAULT 0')
    _add_col(conn, 'transacoes', 'forma', 'TEXT')
    _add_col(conn, 'transacoes', 'usuario_id', 'INTEGER')
    _add_col(conn, 'transacoes', 'pessoa', 'TEXT')
    _add_col(conn, 'transacoes', 'lote', 'INTEGER')   # partes de um mesmo recebimento (Dinheiro + Pix)
    _add_col(conn, 'dizimos', 'usuario_id', 'INTEGER')

    # Migração do modelo antigo (login na própria congregação)
    ccols = _cols(conn, 'congregacoes')
    if 'usuario' in ccols and not conn.execute('SELECT 1 FROM usuarios').fetchone():
        for c in conn.execute('SELECT * FROM congregacoes').fetchall():
            papel = 'admin' if c.get('is_admin') else 'tesoureiro'
            conn.execute('INSERT INTO usuarios (cong_id, nome, usuario, senha_hash, papel, ativo) VALUES (?,?,?,?,?,?)',
                         (None if papel == 'admin' else c['id'], c['nome'], c['usuario'],
                          c['senha_hash'], papel, c['ativo']))
            if papel == 'admin':
                conn.execute('UPDATE congregacoes SET ativo=0 WHERE id=?', (c['id'],))

    # Itens com nomes antigos passam para os nomes atuais (não apaga nada)
    for velho, novo in ITENS_RENOMEADOS.items():
        conn.execute('UPDATE transacoes SET item=? WHERE item=?', (novo, velho))
        conn.execute('''UPDATE orcamento SET item=? WHERE item=? AND NOT EXISTS (SELECT 1 FROM orcamento o2
                        WHERE o2.cong_id=orcamento.cong_id AND o2.tipo=orcamento.tipo AND o2.ano=orcamento.ano AND o2.item=?)''',
                     (novo, velho, novo))

    for livro, tipo, velho, novo in ITENS_UNIFICADOS:
        filtro, args = ('AND livro=?', (livro,)) if livro else ('', ())
        conn.execute(f'UPDATE transacoes SET item=? WHERE item=? AND tipo=? {filtro}', (novo, velho, tipo, *args))
        if livro:   # orçamento é por item: o nome velho segue valendo para os outros livros
            continue
        for o in conn.execute('SELECT * FROM orcamento WHERE item=? AND tipo=?', (velho, tipo)).fetchall():
            alvo = conn.execute('SELECT * FROM orcamento WHERE cong_id=? AND ano=? AND tipo=? AND item=?',
                                (o['cong_id'], o['ano'], tipo, novo)).fetchone()
            if alvo:
                conn.execute('UPDATE orcamento SET orcam_ano=?, orcam_mes=? WHERE id=?',
                             ((alvo['orcam_ano'] or 0) + (o['orcam_ano'] or 0), (alvo['orcam_mes'] or 0) + (o['orcam_mes'] or 0),
                              alvo['id']))
                conn.execute('DELETE FROM orcamento WHERE id=?', (o['id'],))
            else:
                conn.execute('UPDATE orcamento SET item=? WHERE id=?', (novo, o['id']))

    # Regras e dados da conta nacional
    for chave, valor, vig in R.REGRAS_PADRAO:
        conn.execute('INSERT INTO regras (chave, valor, vigencia) VALUES (?,?,?) ON CONFLICT (chave, vigencia) DO NOTHING',
                     (chave, valor, vig))
    for k, v in CONTA_NACIONAL_PADRAO.items():
        conn.execute('INSERT INTO config_nacional (key, value) VALUES (?,?) ON CONFLICT (key) DO NOTHING', (k, v))

    # Primeiro administrador: só por variável de ambiente (nunca senha fixa no código)
    adm_user = os.environ.get('ADMIN_USUARIO', 'admin').strip().lower()
    adm_pass = os.environ.get('ADMIN_SENHA', '')
    tem_admin = conn.execute("SELECT 1 FROM usuarios WHERE papel='admin' AND ativo=1").fetchone()
    if not tem_admin and len(adm_pass) >= 8:
        conn.execute("INSERT INTO usuarios (cong_id, nome, usuario, senha_hash, papel) VALUES (NULL,?,?,?,'admin') "
                     "ON CONFLICT (usuario) DO NOTHING",
                     ('Tesouraria Nacional', adm_user, generate_password_hash(adm_pass)))
    # Recuperação de acesso: com ADMIN_RESETAR=SIM no servidor, o admin volta a ter a senha de ADMIN_SENHA
    # (e o bloqueio por tentativas é limpo). Depois de entrar, apague ADMIN_RESETAR no Render.
    if os.environ.get('ADMIN_RESETAR', '').strip().upper() == 'SIM' and len(adm_pass) >= 8:
        alvo = conn.execute('SELECT id, papel FROM usuarios WHERE usuario=?', (adm_user,)).fetchone()
        if alvo and alvo['papel'] == 'admin':
            conn.execute('UPDATE usuarios SET senha_hash=?, ativo=1 WHERE id=?',
                         (generate_password_hash(adm_pass), alvo['id']))
        elif not alvo:
            conn.execute("INSERT INTO usuarios (cong_id, nome, usuario, senha_hash, papel) VALUES (NULL,?,?,?,'admin')",
                         ('Tesouraria Nacional', adm_user, generate_password_hash(adm_pass)))
        else:
            print(f'ADMIN_RESETAR: o usuário "{adm_user}" existe mas não é admin; nada foi alterado.')
        conn.execute('DELETE FROM login_falhas WHERE chave LIKE ?', (adm_user + '|%',))
        print(f'ADMIN_RESETAR: acesso do usuário "{adm_user}" restaurado. Apague ADMIN_RESETAR no Render.')
    conn.commit()
    conn.close()


# Nomes antigos (sistema anterior) -> nomes atuais
ITENS_RENOMEADOS = {
    'Contribuição Irmão para pastor assembléia': 'Contribuição de irmão para pastor (assembleia)',
    'Of. Ação De Graças': 'Of. Ação de Graças', 'Of. Cultos De Quintas': 'Of. Cultos de Quinta',
    'Of. Cultos De Terças': 'Of. Cultos de Terça', 'Of. Cultos Sábados': 'Of. Cultos de Sábado',
    'Of. Domingos à Noite': 'Of. Domingo à Noite', 'Of. Domingos E.B.D': 'Of. Domingo E.B.D.',
    'Of. Na Refam': 'Of. na Refam', 'Oferta de música': 'Oferta de Música', 'Oferta de obra social': 'Oferta de Obra Social',
    'Parceiros missionários': 'Parceiros Missionários', 'Voto do talento': 'Voto do Talento',
    'Votos Para Construção': 'Votos para Construção', 'Aluguel de Maq. Construção': 'Aluguel de Máquina de Construção',
    'Aluguel Salão': 'Aluguel do Salão', 'Atividades legales': 'Atividades Legais', 'AyudaPastorAux': 'Ajuda ao Pastor Auxiliar',
    'Cafeteria/Restaurante': 'Cafeteria / Restaurante', 'Compra de Materias de Construção': 'Compra de Materiais de Construção',
    'Compra de Utiles de limpeza': 'Compra de Utensílios de Limpeza', 'Comprar artigos de papelaria': 'Artigos de Papelaria',
    'Comprar botijão de gás': 'Botijão de Gás', 'Construção E Reforma': 'Construção e Reforma',
    'Documentação E Escrituras': 'Documentação e Escrituras', 'Eventos E Alimentação': 'Eventos e Alimentação',
    'Manutenção Coz. Da Igreja': 'Manutenção da Cozinha', 'Manutenção de Predio': 'Manutenção do Prédio',
    'Manutenção Do Prédio': 'Manutenção do Prédio', 'Materiais P/ Escritório': 'Materiais de Escritório',
    'Otras Compras pra o Templo': 'Outras Compras para o Templo', 'Otras Saídas de Projetos': 'Outras Saídas de Projetos',
    'Pago de Parcela': 'Pagamento de Parcela', 'Pago Internet': 'Internet', 'Pago Mão de Obra': 'Mão de Obra',
    'produtos de limpeza': 'Produtos de Limpeza', 'Projetos da diretoria local': 'Projetos da Diretoria Local',
    'Serviços Públicos': 'Serviços Públicos (água, luz)', 'Trabalho C/ Crianças': 'Trabalho com Crianças',
    'Trabalho C/ Damas': 'Trabalho com Damas', 'Trabalho C/ Jovens': 'Trabalho com Jovens', 'Viáticos': 'Viagens',
    'Viaticos assambleia': 'Viagem para Assembleia', 'Brechós': 'Brechó', 'Outros Entradas de Projetos': 'Outras Entradas de Projetos',
    'Transferência para o fundo de construção': 'Transferência para o Fundo de Construção',
}


# Itens repetidos unificados (nov/2026). (livro ou None, tipo, nome velho) -> nome único
COLUNAS_DINHEIRO = {
    ('transacoes', 'valor'), ('orcamento', 'orcam_ano'), ('orcamento', 'orcam_mes'),
    ('dizimos', 'dizimo_bruto'), ('dizimos', 'valor_nacional'), ('dizimos', 'valor_fundo_local'),
    ('dizimos', 'valor_liquido'), ('compromissos', 'media'), ('compromissos', 'salario_minimo'),
    ('fechamentos', 'total'), ('fechamentos', 'comprovante_valor'),
}

ITENS_UNIFICADOS = [
    (None, 'Saída', 'Compra de Utensílios de Limpeza', 'Produtos de Limpeza'),
    (None, 'Saída', 'Cafeteria / Restaurante', 'Eventos e Alimentação'),
    (None, 'Saída', 'Eventos', 'Eventos e Alimentação'),
    (None, 'Saída', 'Artigos de Papelaria', 'Papelaria e Escritório'),
    (None, 'Saída', 'Materiais de Escritório', 'Papelaria e Escritório'),
    (None, 'Saída', 'Outros Fundo Local', 'Outras Despesas'),
    (None, 'Saída', 'Vários', 'Outras Despesas'),
    ('Projetos', 'Entrada', 'Votos', 'Votos para Projetos'),
    (None, 'Saída', 'Sustento pastoral (§ 66)', 'Sustento pastoral'),
]
# Nomes que não se oferecem mais, mas continuam válidos nos lançamentos antigos (não dá para separar sozinho)
ITENS_LEGADO = {'Serviços Públicos (água, luz)': 'antigo: use Conta de Água ou Conta de Luz',
                'Votos para Construção': 'no caixa local; os novos vão em Projetos'}


CONTA_NACIONAL_PADRAO = {
    'cnpj': '60.901.725/0001-82',
    'banco': 'Caixa Econômica Federal',
    'agencia': '4717',
    'operacao': '1388',
    'conta': '000739087232-3 (poupança)',
    'pix': '60901725000182 (CNPJ)',
    'favorecido': 'Igreja do Nome de Jesus',
    'endereco_sede': 'R. Trevo do Mato, 199 - Parque Guarani - São Paulo/SP, 08235-740',
    'inicio_uso': '2026-11',
}


def config_nacional():
    with get_db() as conn:
        return {r['key']: r['value'] for r in conn.execute('SELECT key, value FROM config_nacional').fetchall()}


def regras_em(conn, quando=None):
    """Valor de cada regra vigente na data (texto AAAA-MM-DD)."""
    quando = quando or date.today().isoformat()
    out = {}
    for r in conn.execute('SELECT chave, valor, vigencia FROM regras WHERE vigencia <= ? ORDER BY vigencia',
                          (quando,)).fetchall():
        out[r['chave']] = float(r['valor'])
    return out


# ═════════════════════════════════════════════
#  SEGURANÇA
# ═════════════════════════════════════════════
def verificar_senha(stored, senha):
    if stored.startswith(('pbkdf2:', 'scrypt:')):
        return check_password_hash(stored, senha)
    # Formato antigo (SHA-256 sem sal): aceito uma vez e substituído no login
    legado = hashlib.sha256(senha.encode('utf-8')).hexdigest()
    return hmac.compare_digest(stored, legado)


def csrf_token():
    if '_csrf' not in session:
        session['_csrf'] = secrets.token_urlsafe(32)
    return session['_csrf']


app.jinja_env.globals['csrf_token'] = csrf_token


MINUTOS_INATIVO = 30


@app.before_request
def sair_por_inatividade():
    """Fecha a sessão depois de 30 minutos sem uso (celular esquecido, computador compartilhado)."""
    if 'user_id' not in session or request.endpoint in ('static', 'login', 'privacidade'):
        return None
    agora = datetime.now(timezone.utc).timestamp()
    ultimo = session.get('_ultimo', agora)
    if agora - ultimo > MINUTOS_INATIVO * 60:
        session.clear()
        flash(f'Por segurança, a sessão foi encerrada após {MINUTOS_INATIVO} minutos sem uso. Entre de novo.', 'info')
        return redirect(url_for('login'))
    session['_ultimo'] = agora
    return None


@app.after_request
def cabecalhos_seguranca(resp):
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    if app.config.get('SESSION_COOKIE_SECURE'):
        resp.headers.setdefault('Strict-Transport-Security', 'max-age=31536000')
    if 'user_id' in session and request.endpoint != 'static':
        resp.headers['Cache-Control'] = 'no-store'   # botão "voltar" não mostra dados depois de sair
    return resp


@app.route('/privacidade')
def privacidade():
    return render_template('privacidade.html')


@app.before_request
def protecao_csrf():
    if request.method == 'POST' and not app.config.get('TESTING_SEM_CSRF'):
        token = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token')
        if not token or not hmac.compare_digest(token, session.get('_csrf', '')):
            flash('A página expirou. Tente de novo.', 'warning')
            return redirect(request.referrer or url_for('login'))


def auditar(conn, acao, detalhe='', antes=None, depois=None, cong_id=None):
    conn.execute('INSERT INTO auditoria (usuario_id, usuario_nome, cong_id, acao, detalhe, antes, depois) '
                 'VALUES (?,?,?,?,?,?,?)',
                 (session.get('user_id'), session.get('user_nome'),
                  cong_id if cong_id is not None else session.get('cong_id'), acao, detalhe,
                  json.dumps(antes, default=str, ensure_ascii=False) if antes is not None else None,
                  json.dumps(depois, default=str, ensure_ascii=False) if depois is not None else None))


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get('user_id'):
            return redirect(url_for('login', next=request.path))
        return f(*a, **kw)
    return wrapper


def tem_papel(p):
    """Pastor que também é tesoureiro (congregação pequena) tem os dois papéis num só usuário."""
    atual = session.get('papel')
    return atual == p or (atual == 'pastor_tesoureiro' and p in ('pastor', 'tesoureiro'))


app.jinja_env.globals['e_papel'] = tem_papel


def papel_required(*papeis):
    def deco(f):
        @wraps(f)
        def wrapper(*a, **kw):
            if not session.get('user_id'):
                return redirect(url_for('login', next=request.path))
            admin_na_cong = session.get('papel') == 'admin' and session.get('cong_id') and 'tesoureiro' in papeis
            if not any(tem_papel(p) for p in papeis) and not admin_na_cong:
                flash('Você não tem permissão para esta página.', 'danger')
                return redirect(url_for('inicio'))
            return f(*a, **kw)
        return wrapper
    return deco


def cong_required(f):
    """Páginas da tesouraria local: exigem usuário ligado a uma congregação."""
    @wraps(f)
    def wrapper(*a, **kw):
        if not session.get('user_id'):
            return redirect(url_for('login', next=request.path))
        if not session.get('cong_id'):
            return redirect(url_for('nacional_envios'))
        return f(*a, **kw)
    return wrapper


def pode_editar():
    return tem_papel('tesoureiro') or (session.get('papel') == 'admin' and bool(session.get('cong_id')))


def get_cong_id():
    return session.get('cong_id')


def get_cfg():
    cid = get_cong_id()
    if not cid:
        return {'nome_congregacao': 'Tesouraria Nacional', 'ano_atual': str(datetime.now().year)}
    with get_db() as conn:
        rows = conn.execute('SELECT key, value FROM config WHERE cong_id=?', (cid,)).fetchall()
    return {r['key']: r['value'] for r in rows}


def _config_defaults(nome_cong=''):
    return {
        'nome_congregacao': nome_cong or 'Igreja do Nome de Jesus',
        'nome_pastor': '', 'nome_tesoureiro': '', 'nome_auxiliar': '', 'endereco': '',
        'ano_atual': str(datetime.now().year), 'saldo_ano_anterior': '0',
    }


def cadastro_falta(conn, cid, ano, cfg=None):
    """O que falta no cadastro antes de lançar: nomes e a classificação do ano."""
    cfg = cfg if cfg is not None else get_cfg()
    falta = []
    if not cfg.get('nome_pastor') or not cfg.get('nome_tesoureiro'):
        falta.append('os nomes do pastor e do tesoureiro')
    comp = conn.execute('SELECT confirmado_em FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
    if not comp:
        falta.append(f'os dízimos do ano anterior (para definir a classificação e a liquidação de {ano})')
    return falta


def exigir_cadastro(ano):
    """Redireciona ao cadastro se faltar algo. Retorna None quando está tudo certo."""
    cid = get_cong_id()
    with get_db() as conn:
        falta = cadastro_falta(conn, cid, ano)
    if falta:
        flash('Antes de lançar, complete o cadastro: falta ' + ' e '.join(falta) + '.', 'warning')
        return redirect(url_for('configuracoes', ano=ano))
    return None


def mes_travado(conn, cid, ano, mes_nome):
    if mes_nome not in MESES:
        return None
    return conn.execute('SELECT status FROM fechamentos WHERE cong_id=? AND ano=? AND mes=?',
                        (cid, int(ano), R.mes_num(mes_nome))).fetchone()


_RE_BR_MILHAR = re.compile(r'^\d{1,3}(\.\d{3})+(,\d{1,2})?$')   # 1.234 ou 1.234,56
_RE_BR = re.compile(r'^\d+(,\d{1,2})?$')                         # 1234 ou 1234,56
_RE_PONTO_DECIMAL = re.compile(r'^\d+\.\d{1,2}$')                 # 85.50 (teclado numérico do celular)


def parse_valor(txt, minimo=None):
    """Lê um valor em reais. Aceita 1.234,56 · 1234,56 · 1234 · 85.50. Recusa formatos ambíguos
    (1,234.56), mais de 2 casas decimais e valores abaixo do mínimo, em vez de adivinhar."""
    t = (txt or '').strip().replace('R$', '').replace(' ', '').replace('\xa0', '')
    if not t:
        raise ValueError('Informe o valor.')
    if t.startswith('-'):
        raise ValueError('O valor não pode ser negativo.')
    if _RE_BR_MILHAR.match(t) or _RE_BR.match(t):
        v = R.D(t.replace('.', '').replace(',', '.'))
    elif _RE_PONTO_DECIMAL.match(t):
        v = R.D(t)
    else:
        raise ValueError(f'Não entendi o valor "{txt}". Escreva como 1.234,56 (ponto nos milhares e vírgula nos centavos).')
    if v > 10_000_000:
        raise ValueError('Valor acima do limite de R$ 10.000.000,00.')
    v = R.centavos(v)   # Decimal exato; o banco guarda em NUMERIC(14,2)
    if minimo is not None and v < R.D(minimo):
        raise ValueError(f'O valor precisa ser de pelo menos {fmt_brl(minimo)}.')
    return float(v)


def validar_data(txt, ano, mes_nome, obrigatoria=False):
    """Data do lançamento (dd/mm/aaaa): tem que existir e estar perto do mês contábil.
    Devolve (data_formatada, avisos). Data futura ou de outro mês passa, com aviso."""
    t = (txt or '').strip()
    if not t:
        if obrigatoria:
            raise ValueError('Informe a data.')
        return '', []
    try:
        d = datetime.strptime(t, '%d/%m/%Y').date()
    except ValueError:
        raise ValueError(f'A data "{t}" não existe. Use dd/mm/aaaa, por exemplo 05/11/2026.')
    if abs(d.year - int(ano)) > 1:
        raise ValueError(f'A data {d:%d/%m/%Y} está longe demais do ano do lançamento ({ano}). Confira o ano.')
    avisos = []
    if d > date.today():
        avisos.append(f'A data {d:%d/%m/%Y} está no futuro. Confira se não é erro de digitação.')
    elif mes_nome in MESES and (d.year, d.month) != (int(ano), MESES.index(mes_nome) + 1):
        avisos.append(f'A data {d:%d/%m/%Y} não é de {mes_nome}/{ano}, o mês do lançamento. Confira se está certo.')
    return d.strftime('%d/%m/%Y'), avisos


# Menor valor aceito: 5 centavos (a menor moeda em circulação). Rendimentos e tarifas do banco podem ter centavos.
VALOR_MINIMO = 0.05
ITENS_CENTAVOS = {'Rendimentos Bancários', 'Tarifas Bancárias'}


def forma_recibo(txt):
    """Forma de pagamento no recibo: 'Dinheiro R$ 25,00 + PIX R$ 75,00'."""
    partes = []
    for p in (txt or '').split(' + '):
        p = p.strip()
        p = re.sub(r'(?i)\bpix\b', 'PIX', p)
        p = re.sub(r'(?i)\br\$', 'R$', p)
        if p and p[0].islower():
            p = p[0].upper() + p[1:]
        partes.append(p)
    return ' + '.join(partes)


app.jinja_env.filters['forma_recibo'] = forma_recibo


def minimo_do_item(item):
    return 0.01 if item in ITENS_CENTAVOS else VALOR_MINIMO


def ano_arg(padrao=None, nome='ano'):
    """Ano vindo da URL ou do formulário; se vier inválido (ex.: ano=abc), usa o padrão em vez de quebrar a página."""
    try:
        pad = int(padrao) if padrao not in (None, '') else date.today().year
    except (TypeError, ValueError):
        pad = date.today().year
    try:
        a = int(request.values.get(nome, pad))
    except (TypeError, ValueError):
        return pad
    return a if ANOS[0] <= a <= ANOS[-1] else pad


def mes_arg(padrao, minimo=1):
    try:
        m = int(request.args.get('mes', padrao) or padrao)
    except (TypeError, ValueError):
        return padrao
    return m if minimo <= m <= 12 else padrao


def sem_acento(txt):
    return ''.join(c for c in unicodedata.normalize('NFD', str(txt or '')) if unicodedata.category(c) != 'Mn').lower()


def saldos_livros(conn, cid, ano, cfg=None, projetar=False):
    """Saldo de cada livro no ano (com o saldo do ano anterior no caixa local e os repasses entre livros).
    projetar=True soma ao caixa local o fundo local dos dízimos de meses ainda não fechados (entra no fechamento)."""
    cfg = cfg or get_cfg()
    out = {lv: R.D(0) for lv in LIVROS}
    out['FundoLocal'] = R.D(cfg.get('saldo_ano_anterior', 0) or 0)
    for r in conn.execute('''SELECT livro, COALESCE(SUM(CASE WHEN tipo='Entrada' THEN valor ELSE -valor END),0) AS t
                             FROM transacoes WHERE cong_id=? AND ano=? GROUP BY livro''', (cid, ano)).fetchall():
        out[r['livro']] = out.get(r['livro'], R.D(0)) + R.D(r['t'] or 0)
    if projetar:
        fechados = {MESES[f['mes'] - 1] for f in conn.execute('SELECT mes FROM fechamentos WHERE cong_id=? AND ano=?',
                                                                 (cid, ano)).fetchall()}
        out['FundoLocal'] += R.D(R.soma(x['fl'] for x in liquidacao_por_mes(conn, cid, ano) if x['mes'] not in fechados))
    return {k: R.r2(v) for k, v in out.items()}


MES_ORDEM = 'CASE mes ' + ' '.join(f"WHEN '{m}' THEN {i + 1}" for i, m in enumerate(MESES)) + ' ELSE 13 END'


# ═════════════════════════════════════════════
#  FILTROS JINJA
# ═════════════════════════════════════════════
def fmt_brl(value):
    try:
        v = R.centavos(value)
        if v == 0:
            v = abs(v)   # nada de "R$ -0,00"
        return f"R$ {v:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
    except Exception:
        return "R$ 0,00"


def fmt_data(v):
    if not v:
        return '—'
    if isinstance(v, (datetime, date)):
        return v.strftime('%d/%m/%Y')
    s = str(v)
    try:
        return datetime.fromisoformat(s[:19]).strftime('%d/%m/%Y')
    except ValueError:
        return s[:10]


_UNI = ['zero', 'um', 'dois', 'três', 'quatro', 'cinco', 'seis', 'sete', 'oito', 'nove', 'dez', 'onze', 'doze',
        'treze', 'quatorze', 'quinze', 'dezesseis', 'dezessete', 'dezoito', 'dezenove']
_DEZ = ['', '', 'vinte', 'trinta', 'quarenta', 'cinquenta', 'sessenta', 'setenta', 'oitenta', 'noventa']
_CEN = ['', 'cento', 'duzentos', 'trezentos', 'quatrocentos', 'quinhentos', 'seiscentos', 'setecentos',
        'oitocentos', 'novecentos']


def _ate_mil(n):
    if n == 100:
        return 'cem'
    partes = []
    if n >= 100:
        partes.append(_CEN[n // 100]); n %= 100
    if n >= 20:
        partes.append(_DEZ[n // 10]); n %= 10
    if n:
        partes.append(_UNI[n])
    return ' e '.join(partes)


def _inteiro_extenso(n):
    if n == 0:
        return 'zero'
    grupos = [(1_000_000_000, 'bilhão', 'bilhões'), (1_000_000, 'milhão', 'milhões'), (1000, 'mil', 'mil')]
    partes, resto = [], n
    for base, sing, plur in grupos:
        q, resto = divmod(resto, base)
        if q:
            if base == 1000:
                partes.append('mil' if q == 1 else f'{_ate_mil(q)} mil')
            else:
                partes.append(f"{_ate_mil(q)} {sing if q == 1 else plur}")
    if resto:
        sep = ' e ' if partes and (resto < 100 or resto % 100 == 0) else ' '
        return (', '.join(partes) + sep + _ate_mil(resto)) if partes else _ate_mil(resto)
    return ', '.join(partes)


def valor_extenso(v):
    """1250.5 -> 'mil duzentos e cinquenta reais e cinquenta centavos'."""
    v = round(abs(float(v or 0)), 2)
    reais, cent = int(v), int(round((v - int(v)) * 100))
    txt = []
    if reais:
        r = _inteiro_extenso(reais)
        de = ' de' if reais % 1_000_000 == 0 else ''
        txt.append(f"{r}{de} {'real' if reais == 1 else 'reais'}")
    if cent:
        txt.append(f"{_ate_mil(cent)} {'centavo' if cent == 1 else 'centavos'}")
    return ' e '.join(txt) if txt else 'zero real'


app.jinja_env.filters['extenso'] = valor_extenso
app.jinja_env.filters['brl'] = fmt_brl


def fmt_num(value):
    """84000 -> '84.000,00' (para campos de digitação); vazio quando zero."""
    try:
        v = round(float(value or 0), 2)
    except (TypeError, ValueError):
        return ''
    return '' if not v else fmt_brl(v)[3:]


app.jinja_env.filters['num_br'] = fmt_num
app.jinja_env.filters['data'] = fmt_data
app.jinja_env.globals['now'] = datetime.now
app.jinja_env.globals['enumerate'] = enumerate
app.jinja_env.globals['MESES'] = MESES
app.jinja_env.globals['CATEGORIAS_CONG'] = R.CATEGORIAS
app.jinja_env.globals['STATUS_FECH'] = STATUS_FECH
app.jinja_env.globals['PAPEIS'] = PAPEIS


@app.context_processor
def ctx():
    return {'papel': session.get('papel'), 'pode_editar': pode_editar()}


# ═════════════════════════════════════════════
#  LOGIN / LOGOUT
# ═════════════════════════════════════════════
def _agora_utc():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _bloqueado(conn, chave):
    limite = (_agora_utc() - timedelta(minutes=15)).strftime('%Y-%m-%d %H:%M:%S')
    n = conn.execute('SELECT COUNT(*) AS n FROM login_falhas WHERE chave=? AND quando > ?',
                     (chave, limite)).fetchone()['n']
    return n >= 5


def _abrir_sessao(u, cong):
    session.clear()
    session.permanent = True
    session.update(user_id=u['id'], user_nome=u['nome'], usuario=u['usuario'], papel=u['papel'],
                   cong_id=u['cong_id'], cong_nome=cong['nome'] if cong else 'Tesouraria Nacional',
                   is_admin=u['papel'] == 'admin')


# ═════════════════════════════════════════════
#  AUTOCADASTRO: código dos pastores e convite do tesoureiro
# ═════════════════════════════════════════════
def _codigo_pastores(conn, novo=False):
    atual = conn.execute("SELECT value FROM config_nacional WHERE key='codigo_pastores'").fetchone()
    if atual and atual['value'] and not novo:
        return atual['value']
    cod = secrets.token_hex(4).upper()
    conn.execute("INSERT INTO config_nacional (key, value) VALUES ('codigo_pastores',?) "
                 "ON CONFLICT (key) DO UPDATE SET value=excluded.value", (cod,))
    return cod


def _token_convite(conn, cid, novo=False):
    atual = conn.execute("SELECT value FROM config WHERE cong_id=? AND key='convite_token'", (cid,)).fetchone()
    if atual and atual['value'] and not novo:
        return atual['value']
    tok = secrets.token_urlsafe(9)
    conn.execute("INSERT INTO config (cong_id, key, value) VALUES (?,'convite_token',?) "
                 "ON CONFLICT (cong_id, key) DO UPDATE SET value=excluded.value", (cid, tok))
    return tok


def _limite_publico(conn, chave):
    """Freia tentativas em formulários públicos (mesma regra do login)."""
    if _bloqueado(conn, chave):
        raise ValueError('Muitas tentativas. Aguarde 15 minutos e tente de novo.')


def _ip():
    return request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0].strip()


def _validar_pessoa(f):
    nome, email, senha = f.get('nome', '').strip(), f.get('email', '').strip().lower(), f.get('senha', '')
    if not nome:
        raise ValueError('Informe o seu nome completo.')
    if '@' not in email or '.' not in email.split('@')[-1]:
        raise ValueError('Informe um e-mail válido: ele será o seu usuário para entrar.')
    if senha != f.get('senha2', ''):
        raise ValueError('As duas senhas não são iguais.')
    return nome, email, senha


@app.route('/criar-acesso', methods=['GET', 'POST'])
def criar_acesso():
    """O pastor cria a própria congregação e o próprio acesso com o código da região."""
    codigo = (request.values.get('c') or request.form.get('codigo') or '').strip().upper()
    if request.method == 'POST':
        f = request.form
        try:
            with get_db() as conn:
                chave = f'cadastro|{_ip()}'
                _limite_publico(conn, chave)
                if not codigo or codigo != _codigo_pastores(conn):
                    conn.execute('INSERT INTO login_falhas (chave, quando) VALUES (?,?)',
                                 (chave, _agora_utc().strftime('%Y-%m-%d %H:%M:%S')))
                    raise ValueError('Código inválido. Peça o link atualizado à Tesouraria Nacional.')
                nome_cong = f.get('congregacao', '').strip()[:120]
                if len(nome_cong) < 3:
                    raise ValueError('Informe o nome da congregação (ex.: Vila Ramos/SP).')
                existe = conn.execute('SELECT id FROM congregacoes WHERE LOWER(TRIM(nome))=?', (nome_cong.lower(),)).fetchone()
                if existe:
                    raise ValueError(f'A congregação "{nome_cong}" já está cadastrada. Se você é o pastor dela, '
                                     'peça o link de convite a quem já tem acesso ou à Tesouraria Nacional.')
                nome, email, senha = _validar_pessoa(f)
                unico = f.get('tambem_tesoureiro') == '1'
                legado = 'usuario' in _cols(conn, 'congregacoes')
                if legado:
                    cid = conn.insert('INSERT INTO congregacoes (nome, usuario, senha_hash) VALUES (?,?,?)',
                                      (nome_cong, 'cong-' + secrets.token_hex(6), '-'))
                else:
                    cid = conn.insert('INSERT INTO congregacoes (nome) VALUES (?)', (nome_cong,))
                padrao = _config_defaults(nome_cong)
                padrao['nome_pastor'] = nome
                if unico:
                    padrao['nome_tesoureiro'] = nome
                for k, v in padrao.items():
                    conn.execute('INSERT INTO config (cong_id, key, value) VALUES (?,?,?) ON CONFLICT (cong_id, key) DO NOTHING',
                                 (cid, k, v))
                uid = _novo_usuario(conn, cid, nome, email, senha, 'pastor_tesoureiro' if unico else 'pastor')
                auditar(conn, 'autocadastro.pastor', f'{nome_cong} — {nome}', cong_id=cid)
                u = conn.execute('SELECT * FROM usuarios WHERE id=?', (uid,)).fetchone()
                cong = conn.execute('SELECT * FROM congregacoes WHERE id=?', (cid,)).fetchone()
            _abrir_sessao(u, cong)
            flash('Bem-vindo! Sua congregação e seu acesso foram criados. '
                  + ('Agora preencha o cadastro e clique em "Salvar cadastro".' if unico else
                     'Convide o tesoureiro com o link desta página e depois preencham o cadastro.'), 'success')
            return redirect(url_for('configuracoes'))
        except ValueError as e:
            flash(str(e), 'danger')
    return render_template('acesso.html', modo='pastor', codigo=codigo, form=request.form)


@app.route('/convite/<token>', methods=['GET', 'POST'])
def convite(token):
    """O tesoureiro entra na congregação certa pelo link que o pastor enviou."""
    with get_db() as conn:
        row = conn.execute("SELECT c.* FROM config f JOIN congregacoes c ON c.id=f.cong_id "
                           "WHERE f.key='convite_token' AND f.value=? AND c.ativo=1", (token,)).fetchone()
    if not row:
        flash('Este link de convite não vale mais. Peça um link novo ao pastor.', 'danger')
        return redirect(url_for('login'))
    if request.method == 'POST':
        try:
            with get_db() as conn:
                _limite_publico(conn, f'convite|{_ip()}')
                nome, email, senha = _validar_pessoa(request.form)
                uid = _novo_usuario(conn, row['id'], nome, email, senha, 'tesoureiro')
                tem_nome = conn.execute("SELECT value FROM config WHERE cong_id=? AND key='nome_tesoureiro'", (row['id'],)).fetchone()
                if not (tem_nome and tem_nome['value']):
                    conn.execute("INSERT INTO config (cong_id, key, value) VALUES (?,'nome_tesoureiro',?) "
                                 "ON CONFLICT (cong_id, key) DO UPDATE SET value=excluded.value", (row['id'], nome))
                auditar(conn, 'autocadastro.tesoureiro', f'{row["nome"]} — {nome}', cong_id=row['id'])
                u = conn.execute('SELECT * FROM usuarios WHERE id=?', (uid,)).fetchone()
            _abrir_sessao(u, row)
            flash(f'Bem-vindo à tesouraria de {row["nome"]}! Confira o cadastro e clique em "Salvar cadastro".', 'success')
            return redirect(url_for('configuracoes'))
        except ValueError as e:
            flash(str(e), 'danger')
    return render_template('acesso.html', modo='tesoureiro', cong=row, form=request.form)


@app.route('/convite-novo', methods=['POST'])
@cong_required
def convite_novo():
    if not (tem_papel('pastor') or session.get('papel') == 'admin'):
        abort(403)
    with get_db() as conn:
        _token_convite(conn, get_cong_id(), novo=True)
    flash('Link de convite novo gerado. O link antigo deixou de valer.', 'success')
    return redirect(url_for('configuracoes'))


@app.route('/admin/codigo-pastores', methods=['POST'])
@papel_required('admin')
def admin_codigo_pastores():
    with get_db() as conn:
        _codigo_pastores(conn, novo=True)
    flash('Código novo gerado. O link antigo dos pastores deixou de valer.', 'success')
    return redirect(url_for('admin'))


@app.errorhandler(ValueError)
def _dado_invalido(e):
    """Um dado inválido na URL ou no formulário não derruba a página (era erro 500)."""
    app.logger.warning('Dado inválido em %s: %s', request.path, e)
    if request.method == 'POST' and request.referrer and request.referrer.startswith(request.host_url):
        flash('Algum dado do formulário veio inválido. Confira e tente de novo.', 'danger')
        return redirect(request.referrer)
    return ('<p style="font-family:sans-serif;padding:24px">Endereço com dado inválido. '
            '<a href="/inicio">Voltar ao início</a></p>', 400)


@app.route('/login', methods=['GET', 'POST'])
def login():
    if session.get('user_id'):
        return redirect(url_for('inicio'))
    with get_db() as conn:
        sem_admin = not conn.execute("SELECT 1 FROM usuarios WHERE papel='admin' AND ativo=1").fetchone()
    if request.method == 'POST':
        usuario = request.form.get('usuario', '').strip().lower()
        senha = request.form.get('senha', '')
        chave = f"{usuario}|{request.headers.get('X-Forwarded-For', request.remote_addr or '').split(',')[0]}"
        with get_db() as conn:
            if _bloqueado(conn, chave):
                flash('Muitas tentativas. Aguarde 15 minutos e tente de novo.', 'danger')
                return render_template('login.html', sem_admin=sem_admin)
            u = conn.execute('SELECT * FROM usuarios WHERE usuario=? AND ativo=1', (usuario,)).fetchone()
            cong = None
            if u and u['cong_id']:
                cong = conn.execute('SELECT * FROM congregacoes WHERE id=?', (u['cong_id'],)).fetchone()
            if u and verificar_senha(u['senha_hash'], senha) and (not u['cong_id'] or (cong and cong['ativo'])):
                if not u['senha_hash'].startswith(('pbkdf2:', 'scrypt:')):
                    conn.execute('UPDATE usuarios SET senha_hash=? WHERE id=?', (generate_password_hash(senha), u['id']))
                conn.execute('DELETE FROM login_falhas WHERE chave=?', (chave,))
                _abrir_sessao(u, cong)
                nxt = request.args.get('next', '')
                if not nxt.startswith('/') or nxt.startswith('//'):
                    nxt = url_for('inicio')
                return redirect(nxt)
            # senha certa, mas o acesso foi desativado (ex.: congregação de teste arquivada): dizer o caminho
            inativo = conn.execute('SELECT * FROM usuarios WHERE usuario=? AND ativo=0', (usuario,)).fetchone()
            if not u and inativo and verificar_senha(inativo['senha_hash'], senha):
                flash('Este acesso era do período de teste e foi desativado. Crie o seu acesso novo pelo link '
                      'que a Tesouraria Nacional enviou aos pastores (ou pelo convite do seu pastor, se você é tesoureiro).',
                      'warning')
                return render_template('login.html', sem_admin=sem_admin)
            conn.execute('INSERT INTO login_falhas (chave, quando) VALUES (?,?)',
                         (chave, _agora_utc().strftime('%Y-%m-%d %H:%M:%S')))
        flash('Usuário ou senha incorretos.', 'danger')
    return render_template('login.html', sem_admin=sem_admin)


@app.route('/logout')
def logout():
    session.clear()
    flash('Sessão encerrada.', 'info')
    return redirect(url_for('login'))


@app.route('/ver/<int:cid>')
@papel_required('admin', 'supervisor')
def ver_congregacao(cid):
    with get_db() as conn:
        c = conn.execute('SELECT * FROM congregacoes WHERE id=?', (cid,)).fetchone()
    if not c:
        abort(404)
    session['cong_id'] = c['id']
    session['cong_nome'] = c['nome']
    return redirect(url_for('dashboard'))


@app.route('/ver/nacional')
@papel_required('admin', 'supervisor')
def ver_nacional():
    session['cong_id'] = None
    session['cong_nome'] = 'Tesouraria Nacional'
    return redirect(url_for('nacional_inicio'))


@app.context_processor
def ctx_congregacoes():
    if session.get('papel') in ('admin', 'supervisor'):
        try:
            with get_db() as conn:
                lista = conn.execute('SELECT id, nome FROM congregacoes WHERE ativo=1 ORDER BY nome').fetchall()
        except Exception:
            lista = []
        return {'lista_congregacoes': lista}
    return {'lista_congregacoes': []}


@app.route('/inicio')
@login_required
def inicio():
    if session.get('cong_id'):
        return redirect(url_for('dashboard'))
    return redirect(url_for('nacional_inicio'))


# ═════════════════════════════════════════════
#  DASHBOARD
# ═════════════════════════════════════════════
@app.route('/')
@cong_required
def dashboard():
    """Página inicial: resumo do mês e caminhos guiados."""
    cfg = get_cfg()
    cid = get_cong_id()
    hoje = date.today()
    ano = ano_arg(hoje.year)
    mes = mes_arg(hoje.month)
    nome_mes = MESES[mes - 1]
    with get_db() as conn:
        def soma(where, params):
            return conn.execute('SELECT COALESCE(SUM(valor),0) AS t FROM transacoes WHERE cong_id=? AND ano=? '
                                'AND COALESCE(transferencia,0)=0 ' + where, (cid, ano, *params)).fetchone()['t']
        ent_mes = soma("AND mes=? AND tipo='Entrada'", (nome_mes,))
        sai_mes = soma("AND mes=? AND tipo='Saída'", (nome_mes,))
        diz_mes = conn.execute('SELECT COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? AND mes=?',
                               (cid, ano, nome_mes)).fetchone()['t']
        ent_ano = soma("AND tipo='Entrada'", ())
        sai_ano = soma("AND tipo='Saída'", ())
        orc = conn.execute("SELECT COALESCE(SUM(orcam_ano),0) AS t FROM orcamento WHERE cong_id=? AND ano=? AND tipo='Saída'",
                           (cid, ano)).fetchone()['t']
        n_mes = conn.execute('SELECT COUNT(*) AS n FROM transacoes WHERE cong_id=? AND ano=? AND mes=? AND origem IS NULL',
                             (cid, ano, nome_mes)).fetchone()['n']
        fech = conn.execute('SELECT * FROM fechamentos WHERE cong_id=? AND ano=? AND mes=?', (cid, ano, mes)).fetchone()
        livros = {}
        for lv in LIVROS:
            r = conn.execute('''SELECT SUM(CASE WHEN tipo='Entrada' THEN valor ELSE 0 END) AS e,
                                       SUM(CASE WHEN tipo='Saída' THEN valor ELSE 0 END) AS s
                                FROM transacoes WHERE cong_id=? AND ano=? AND mes=? AND livro=?''',
                             (cid, ano, nome_mes, lv)).fetchone()
            livros[lv] = {'e': r['e'] or 0, 's': r['s'] or 0}
        recentes = conn.execute('SELECT * FROM transacoes WHERE cong_id=? AND origem IS NULL ORDER BY id DESC LIMIT 6',
                                (cid,)).fetchall()
        comp = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
        falta = cadastro_falta(conn, cid, ano, cfg)
        sl = saldos_livros(conn, cid, ano, cfg)
        sem_comp = conn.execute('''SELECT COUNT(*) AS n FROM transacoes t WHERE t.cong_id=? AND t.ano=? AND t.tipo='Saída'
                                   AND t.origem IS NULL AND NOT EXISTS (SELECT 1 FROM anexos a WHERE a.transacao_id=t.id)''',
                                (cid, ano)).fetchone()['n']
    saldo_ant = float(cfg.get('saldo_ano_anterior', 0) or 0)
    return render_template('inicio.html', falta=falta, comp=comp, cfg=cfg, ano=ano, mes=mes, nome_mes=nome_mes, anos=ANOS,
                           ent_mes=ent_mes, sai_mes=sai_mes, diz_mes=diz_mes, saldo=saldo_ant + ent_ano - sai_ano,
                           orc=orc, sai_ano=sai_ano, n_mes=n_mes, fech=fech, livros=livros, livros_labels=LIVROS_LABELS,
                           recentes=recentes, sem_comp=sem_comp,
                           disponivel=sl['FundoLocal'] + sl['Projetos'], a_enviar=sl['Envios'] + sl['LiqDízimos'])


@app.route('/visao-geral')
@cong_required
def visao_geral():
    return redirect(url_for('balanco', ano=request.args.get('ano', date.today().year)))   # unificado no Balanço


def _visao_geral_antiga():
    cfg = get_cfg()
    cid = get_cong_id()
    ano = ano_arg(cfg.get('ano_atual', datetime.now().year))
    with get_db() as conn:
        base = 'FROM transacoes WHERE cong_id=? AND ano=? AND COALESCE(transferencia,0)=0'
        totais = conn.execute(f'SELECT tipo, COALESCE(SUM(valor),0) AS total {base} GROUP BY tipo', (cid, ano)).fetchall()
        total_e = sum(r['total'] for r in totais if r['tipo'] == 'Entrada')
        total_s = sum(r['total'] for r in totais if r['tipo'] == 'Saída')
        saldo_ant = float(cfg.get('saldo_ano_anterior', 0) or 0)
        saldo = saldo_ant + total_e - total_s
        por_livro = conn.execute(f'''SELECT livro,
                SUM(CASE WHEN tipo='Entrada' THEN valor ELSE 0 END) AS entradas,
                SUM(CASE WHEN tipo='Saída' THEN valor ELSE 0 END) AS saidas
                {base} GROUP BY livro''', (cid, ano)).fetchall()
        fluxo_mensal = []
        for mes in MESES:
            row = conn.execute(f'''SELECT SUM(CASE WHEN tipo='Entrada' THEN valor ELSE 0 END) AS e,
                   SUM(CASE WHEN tipo='Saída' THEN valor ELSE 0 END) AS s {base} AND mes=?''', (cid, ano, mes)).fetchone()
            fluxo_mensal.append({'mes': mes[:3].capitalize(), 'e': round(row['e'] or 0, 2), 's': round(row['s'] or 0, 2)})
        top_saidas = conn.execute(f'''SELECT item, SUM(valor) AS total {base} AND tipo='Saída'
                GROUP BY item ORDER BY total DESC LIMIT 7''', (cid, ano)).fetchall()
        recentes = conn.execute('SELECT * FROM transacoes WHERE cong_id=? AND ano=? ORDER BY id DESC LIMIT 10',
                                (cid, ano)).fetchall()
        pend = conn.execute('SELECT mes, status FROM fechamentos WHERE cong_id=? AND ano=?', (cid, ano)).fetchall()
    return render_template('dashboard.html',
        cfg=cfg, ano=ano, anos=ANOS, total_e=total_e, total_s=total_s, saldo=saldo, saldo_ant=saldo_ant,
        por_livro=por_livro, fluxo_mensal=json.dumps(fluxo_mensal),
        top_saidas=json.dumps([{'item': r['item'], 'total': round(r['total'], 2)} for r in top_saidas]),
        recentes=recentes, livros_labels=LIVROS_LABELS, fechamentos={p['mes']: p['status'] for p in pend})


# ═════════════════════════════════════════════
#  LANÇAMENTOS
# ═════════════════════════════════════════════
def _comprimir_imagem(dados):
    """Reduz fotos de comprovante para cerca de 150-300 KB (banco gratuito tem 1 GB)."""
    from PIL import Image, ImageOps
    im = Image.open(io.BytesIO(dados))
    im = ImageOps.exif_transpose(im).convert('RGB')
    im.thumbnail((1600, 1600))
    out = io.BytesIO()
    im.save(out, 'JPEG', quality=70, optimize=True)
    return out.getvalue()


def _ler_anexo(campo):
    f = request.files.get(campo)
    if not f or not f.filename:
        return None
    dados = f.read()
    tipo = f.mimetype or 'application/octet-stream'
    if tipo not in TIPOS_ANEXO:
        raise ValueError('Envie o comprovante em PDF, JPG ou PNG.')
    nome = os.path.basename(f.filename)[:120]
    if tipo.startswith('image/'):
        try:
            dados = _comprimir_imagem(dados)
        except Exception:
            raise ValueError('Não foi possível ler a imagem. Envie em JPG, PNG ou PDF.')
        tipo = 'image/jpeg'
        nome = os.path.splitext(nome)[0] + '.jpg'
    elif len(dados) > MAX_PDF:
        raise ValueError('O PDF passa de 2 MB. Envie uma foto do comprovante ou um PDF menor.')
    return {'nome': nome, 'tipo': tipo, 'dados': dados}


def _voltar_lancar(**extra):
    """Se veio do assistente, volta para ele com o que foi digitado (o navegador restaura o rascunho)."""
    if request.form.get('voltar') != 'lancar':
        return None
    return redirect(url_for('lancar', tipo=request.form.get('tipo', ''), restaurar=1, **extra))


@app.route('/lancamentos', methods=['GET', 'POST'])
@cong_required
def lancamentos():
    cfg = get_cfg()
    cid = get_cong_id()
    ano_sel = ano_arg(cfg.get('ano_atual', datetime.now().year))
    mes_sel = request.args.get('mes', '')
    livro_sel = request.args.get('livro', '')

    if request.method == 'POST':
        if not pode_editar():
            abort(403)
        try:
            livro, tipo, item = request.form['livro'], request.form['tipo'], request.form['item']
            if livro not in CATEGORIAS or tipo not in ('Entrada', 'Saída') or item not in CATEGORIAS[livro][tipo]:
                raise ValueError('Escolha o livro, o tipo e o item da lista.')
            valor = parse_valor(request.form['valor'], minimo=minimo_do_item(item))
            mes, ano = request.form['mes'], int(request.form['ano'])
            if mes not in MESES:
                raise ValueError('Mês inválido.')
            data_reg, avisos_data = validar_data(request.form.get('data_registro') or date.today().strftime('%d/%m/%Y'),
                                                 ano, mes)
            forma = request.form.get('forma')
            partes = [(valor, forma if forma in FORMAS else None)]
            if forma == 'Dinheiro + Pix':
                pix = parse_valor(request.form.get('valor_pix', ''), minimo=VALOR_MINIMO)
                if not 0 < pix < valor:
                    raise ValueError('Informe quanto entrou em Pix: tem que ser maior que zero e menor que o total.')
                partes = [(round(valor - pix, 2), 'Dinheiro'), (pix, 'Pix')]
            anexo = _ler_anexo('anexo')
        except (ValueError, KeyError) as e:
            msg = str(e) if str(e) and 'could not convert' not in str(e) else 'Confira o valor: use só números, como 1.234,56.'
            flash(msg, 'danger')
            return _voltar_lancar() or redirect(url_for('lancamentos', ano=ano_sel, mes=mes_sel))
        bloqueio = exigir_cadastro(ano)
        if bloqueio:
            return bloqueio
        with get_db() as conn:
            if mes_travado(conn, cid, ano, mes):
                flash(f'{mes.capitalize()}/{ano} já foi fechado. Peça ao pastor para reabrir o mês.', 'danger')
                return _voltar_lancar() or redirect(url_for('lancamentos', ano=ano, mes=mes))
            if tipo == 'Saída' and not request.form.get('confirmo_negativo'):
                saldo_lv = saldos_livros(conn, cid, ano, cfg, projetar=True).get(livro, 0.0)
                if valor > saldo_lv + 0.005:
                    flash(f'Esta saída de {fmt_brl(valor)} deixa o livro {LIVRO_NOME[livro]} negativo '
                          f'(saldo atual {fmt_brl(saldo_lv)}). Confira se não sobrou um zero. Se o valor está certo, '
                          'marque "Confirmo" e registre de novo.', 'warning')
                    return _voltar_lancar(negativo=1) or redirect(url_for('lancamentos', ano=ano, mes=mes))
            obs = request.form.get('obs', '')[:300]
            tid = None
            for v_parte, f_parte in partes:
                obs_parte = obs if len(partes) == 1 else (f'{obs} · ' if obs else '') + f'parte em {f_parte} de {fmt_brl(valor)}'
                novo = conn.insert('''INSERT INTO transacoes (cong_id,livro,tipo,item,valor,mes,ano,data_registro,obs,forma,usuario_id,pessoa)
                                      VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                                   (cid, livro, tipo, item, v_parte, mes, ano, data_reg,
                                    obs_parte[:300], f_parte, session['user_id'], request.form.get('pessoa', '').strip()[:120] or None))
                tid = tid or novo
                if len(partes) > 1:
                    conn.execute('UPDATE transacoes SET lote=? WHERE id=?', (tid, novo))
            if anexo:
                conn.execute('INSERT INTO anexos (transacao_id, nome, tipo, dados) VALUES (?,?,?,?)',
                             (tid, anexo['nome'], anexo['tipo'], anexo['dados']))
        msg = f'{tipo} de {fmt_brl(valor)} registrada: {item}.' + (
            f' Separada em dinheiro ({fmt_brl(partes[0][0])}) e Pix ({fmt_brl(partes[1][0])}).' if len(partes) == 2 else '')
        if tipo == 'Saída' and not anexo:
            msg += ' Falta o comprovante: anexe agora ou depois, em Lançamentos (botão do clipe).'
            flash(msg, 'warning')
        else:
            flash(msg, 'success')
        for a in avisos_data:
            flash(a, 'warning')
        if request.form.get('voltar') == 'lancar':
            return redirect(url_for('lancar', tipo=tipo, ultimo=tid))
        return redirect(url_for('lancamentos', ano=ano, mes=mes))

    with get_db() as conn:
        q = '''SELECT t.*, (SELECT COUNT(*) FROM anexos a WHERE a.transacao_id=t.id) AS n_anexos
               FROM transacoes t WHERE t.cong_id=? AND t.ano=?'''
        p = [cid, ano_sel]
        if mes_sel:
            q += ' AND t.mes=?'
            p.append(mes_sel)
        if livro_sel in LIVROS:
            q += ' AND t.livro=?'
            p.append(livro_sel)
        if request.args.get('sem_comprovante'):
            q += " AND t.tipo='Saída' AND t.origem IS NULL AND NOT EXISTS (SELECT 1 FROM anexos a WHERE a.transacao_id=t.id)"
        q += ' ORDER BY t.id DESC'
        lista = conn.execute(q, p).fetchall()
        travados = {MESES[f['mes'] - 1] for f in
                    conn.execute('SELECT mes FROM fechamentos WHERE cong_id=? AND ano=?', (cid, ano_sel)).fetchall()}
    # Num livro só, os repasses internos contam (o aporte dos dízimos é entrada do caixa local);
    # em "todos os lançamentos" não contam, para não somar o mesmo dinheiro duas vezes.
    vis = lista if livro_sel in LIVROS else [t for t in lista if not t.get('transferencia')]
    total_e = sum(t['valor'] for t in vis if t['tipo'] == 'Entrada')
    total_s = sum(t['valor'] for t in vis if t['tipo'] == 'Saída')
    saldo_inicial = float(cfg.get('saldo_ano_anterior', 0) or 0) if livro_sel == 'FundoLocal' and not mes_sel else 0.0
    return render_template('lancamentos.html',
        cfg=cfg, categorias=CATEGORIAS, meses=MESES, anos=ANOS, livros=LIVROS, formas=FORMAS,
        livros_labels=LIVROS_LABELS, transacoes=lista, travados=travados,
        ano_sel=ano_sel, mes_sel=mes_sel, livro_sel=livro_sel, total_e=total_e, total_s=total_s, saldo_inicial=saldo_inicial,
        sem_comprovante=bool(request.args.get('sem_comprovante')))


GRUPOS_LANCAR = {
    'Entrada': [('FundoLocal', 'Caixa local', 'Ofertas dos cultos, votos, ofertas especiais'),
                ('Projetos', 'Projetos', 'Cantina, brechó, vendas, votos para construção'),
                ('Envios', 'Envios (vão para a nacional)', 'Ofertas missionárias, Raios de Luz, Safras, distritais')],
    'Saída': [('FundoLocal', 'Caixa local', 'Aluguel, água e luz, manutenção, materiais, evangelismo'),
              ('Projetos', 'Projetos', 'Compras e gastos dos projetos e da construção')],
}


@app.route('/lancar')
@cong_required
def lancar():
    if not pode_editar():
        flash('Somente o tesoureiro registra lançamentos.', 'info')
        return redirect(url_for('lancamentos'))
    hoje = date.today()
    bloqueio = exigir_cadastro(hoje.year)
    if bloqueio:
        return bloqueio
    tipo = request.args.get('tipo', '')
    if tipo not in ('Entrada', 'Saída'):
        tipo = ''
    grupos = []
    for livro, rotulo, ajuda in GRUPOS_LANCAR.get(tipo, []):
        grupos.append({'livro': livro, 'rotulo': rotulo, 'ajuda': ajuda, 'itens': CATEGORIAS[livro][tipo]})
    ultimo = None
    if request.args.get('ultimo', '').isdigit():
        with get_db() as conn:
            ultimo = conn.execute('''SELECT t.*, (SELECT COUNT(*) FROM anexos a WHERE a.transacao_id=t.id) AS n_anexos,
                                            (SELECT SUM(x.valor) FROM transacoes x WHERE x.lote=t.id AND x.cong_id=t.cong_id) AS total_lote
                                     FROM transacoes t WHERE t.id=? AND t.cong_id=?''',
                                  (int(request.args['ultimo']), get_cong_id())).fetchone()
    with get_db() as conn:
        saldos = saldos_livros(conn, get_cong_id(), hoje.year, projetar=True)
    return render_template('lancar.html', cfg=get_cfg(), tipo=tipo, grupos=grupos, meses=MESES, anos=ANOS, formas=FORMAS,
                           ultimo=ultimo, saldos=saldos, livro_nome=LIVRO_NOME,
                           restaurar=bool(request.args.get('restaurar')), negativo=bool(request.args.get('negativo')),
                           envios_auto={
                               'liq': ['Dízimo dos Dízimos 10%', 'Nivelação 5% (se houver)', 'Betel 4%',
                                       'Aporte ao fundo local', 'Sustento pastoral'],
                               'nac': [rot for _, rot, _ in R.LINHAS_NACIONAL],
                               'reg': [rot for _, rot, _ in R.LINHAS_DISTRITAL]},
                           mes_atual=MESES[hoje.month - 1], ano_atual=hoje.year,
                           livro=request.args.get('livro', ''), item=request.args.get('item', ''))


@app.route('/livro-do-mes')
@cong_required
def livro_do_mes():
    """Livro caixa para imprimir: do mês ou do ano, de todos os livros ou de um só."""
    cfg = get_cfg()
    cid = get_cong_id()
    hoje = date.today()
    ano = ano_arg(hoje.year)
    anual = request.args.get('periodo') == 'ano'
    mes = 12 if anual else mes_arg(hoje.month)
    if not 1 <= mes <= 12:
        abort(400)
    nome_mes = MESES[mes - 1]
    meses_mov = MESES if anual else [nome_mes]
    anteriores = [] if anual else MESES[:mes - 1]
    so_livro = request.args.get('livro', '')
    livros = [so_livro] if so_livro in LIVROS else LIVROS
    saldo_ano_ant = float(cfg.get('saldo_ano_anterior', 0) or 0)

    def ordem(t):
        try:
            d = datetime.strptime(t['data_registro'] or '', '%d/%m/%Y')
        except ValueError:
            d = datetime(ano, R.mes_num(t['mes']), 28)
        return (R.mes_num(t['mes']), d, t['id'])

    blocos = []
    with get_db() as conn:
        for lv in livros:
            ant = 0.0
            if anteriores:
                marcas = ','.join('?' * len(anteriores))
                r = conn.execute(f'''SELECT SUM(CASE WHEN tipo='Entrada' THEN valor ELSE -valor END) AS t
                                     FROM transacoes WHERE cong_id=? AND ano=? AND livro=? AND mes IN ({marcas})''',
                                 (cid, ano, lv, *anteriores)).fetchone()
                ant = r['t'] or 0.0
            if lv == 'FundoLocal':
                ant += saldo_ano_ant
            marcas = ','.join('?' * len(meses_mov))
            movs = sorted(conn.execute(f'SELECT * FROM transacoes WHERE cong_id=? AND ano=? AND livro=? AND mes IN ({marcas})',
                                       (cid, ano, lv, *meses_mov)).fetchall(), key=ordem)
            linhas, saldo, te, ts = [], ant, 0.0, 0.0
            for t in movs:
                if t['tipo'] == 'Entrada':
                    saldo += t['valor']; te += t['valor']
                else:
                    saldo -= t['valor']; ts += t['valor']
                linhas.append({'t': t, 'saldo': saldo})
            blocos.append({'livro': lv, 'rotulo': LIVRO_NOME[lv], 'anterior': ant, 'linhas': linhas,
                           'entradas': te, 'saidas': ts, 'final': saldo})
        marcas = ','.join('?' * len(meses_mov))
        dizimos_mes = [] if so_livro else sorted(conn.execute(
            f'SELECT * FROM dizimos WHERE cong_id=? AND ano=? AND mes IN ({marcas})', (cid, ano, *meses_mov)).fetchall(),
            key=lambda d: (R.mes_num(d['mes']), d['id']))
        fech = None if anual else conn.execute('SELECT * FROM fechamentos WHERE cong_id=? AND ano=? AND mes=?',
                                               (cid, ano, mes)).fetchone()
        cong = conn.execute('SELECT * FROM congregacoes WHERE id=?', (cid,)).fetchone()
    titulo = ('LIVRO CAIXA DO ANO' if anual else 'LIVRO CAIXA DO MÊS') if not so_livro else \
             f"LIVRO {LIVRO_NOME[so_livro].upper()} — {'ANO' if anual else 'MÊS'}"
    periodo_txt = f'Ano de {ano}' if anual else f'{nome_mes.capitalize()} de {ano}'
    return render_template('livro_do_mes.html', cfg=cfg, cong=cong, ano=ano, mes=mes, nome_mes=nome_mes, blocos=blocos,
                           dizimos_mes=dizimos_mes, fech=fech, anual=anual, titulo=titulo, periodo_txt=periodo_txt,
                           total_e=sum(b['entradas'] for b in blocos), total_s=sum(b['saidas'] for b in blocos),
                           total_ant=sum(b['anterior'] for b in blocos), total_final=sum(b['final'] for b in blocos))


# ═════════════════════════════════════════════
#  RECIBOS
# ═════════════════════════════════════════════
@app.route('/recibo/<tipo>/<int:rid>')
@cong_required
def recibo(tipo, rid):
    """Recibo em duas vias para imprimir (lançamento ou dízimo)."""
    cid = get_cong_id()
    with get_db() as conn:
        if tipo == 'lancamento':
            r = conn.execute('SELECT * FROM transacoes WHERE id=? AND cong_id=?', (rid, cid)).fetchone()
            if not r or r['origem']:
                abort(404)
            entrada = r['tipo'] == 'Entrada'
            valor, forma, obs, numero = r['valor'], r['forma'] or '', r['obs'] or '', f"L-{rid:05d}"
            if r.get('lote'):   # Dinheiro + Pix: um recibo só, pelo total
                partes = conn.execute('SELECT * FROM transacoes WHERE lote=? AND cong_id=? ORDER BY id',
                                      (r['lote'], cid)).fetchall()
                valor = round(sum(x['valor'] for x in partes), 2)
                forma = ' + '.join(f"{x['forma']} {fmt_brl(x['valor'])}" for x in partes)
                obs = re.sub(r'\s*·?\s*parte em \w+ de R\$ [\d.,]+$', '', partes[0]['obs'] or '').strip()
                numero = f"L-{r['lote']:05d}"
            dados = {'numero': numero, 'valor': valor, 'data': r['data_registro'] or '',
                     'entrada': entrada, 'pessoa': r['pessoa'] or '', 'forma': forma,
                     'referente': f"{r['item']} ({LIVRO_NOME.get(r['livro'], r['livro'])}) — {r['mes']}/{r['ano']}",
                     'obs': obs}
        elif tipo == 'dizimo':
            r = conn.execute('SELECT * FROM dizimos WHERE id=? AND cong_id=?', (rid, cid)).fetchone()
            if not r:
                abort(404)
            dados = {'numero': f"D-{rid:05d}", 'valor': r['dizimo_bruto'], 'data': r['data_registro'] or '',
                     'entrada': True, 'pessoa': '', 'forma': '', 'referente': f"Dízimos — {r['mes']}/{r['ano']}",
                     'obs': r['obs'] or ''}
        else:
            abort(404)
        cong = conn.execute('SELECT * FROM congregacoes WHERE id=?', (cid,)).fetchone()
    return render_template('recibo.html', cfg=get_cfg(), cong=cong, r=dados)


# ═════════════════════════════════════════════
#  IMPRIMIR (central de impressão) E BALANÇO
# ═════════════════════════════════════════════
@app.route('/imprimir')
@cong_required
def imprimir():
    cid = get_cong_id()
    hoje = date.today()
    ano = ano_arg(hoje.year)
    mes = mes_arg(hoje.month)
    with get_db() as conn:
        fechs = conn.execute('SELECT * FROM fechamentos WHERE cong_id=? AND ano=? ORDER BY mes', (cid, ano)).fetchall()
        recentes = conn.execute('SELECT * FROM transacoes WHERE cong_id=? AND origem IS NULL ORDER BY id DESC LIMIT 10',
                                (cid,)).fetchall()
    return render_template('imprimir.html', cfg=get_cfg(), ano=ano, mes=mes, anos=ANOS, fechs=fechs, recentes=recentes,
                           livros=LIVROS, livro_nome=LIVRO_NOME)


@app.route('/balanco')
@cong_required
def balanco():
    """Balanço do ano (ou de um mês) com gráficos: por livro, por item, mês a mês e orçado x realizado."""
    cfg = get_cfg()
    cid = get_cong_id()
    hoje = date.today()
    ano = ano_arg(hoje.year)
    mes = mes_arg(0, minimo=0)
    meses_sel = [MESES[mes - 1]] if 1 <= mes <= 12 else MESES
    anteriores = MESES[:mes - 1] if 1 <= mes <= 12 else []
    saldo_ano_ant = float(cfg.get('saldo_ano_anterior', 0) or 0)
    mk = ','.join('?' * len(meses_sel))
    real = 'COALESCE(transferencia,0)=0'
    with get_db() as conn:
        livros = []
        for lv in LIVROS:
            ant = saldo_ano_ant if lv == 'FundoLocal' else 0.0
            if anteriores:
                ma = ','.join('?' * len(anteriores))
                ant += conn.execute(f'''SELECT COALESCE(SUM(CASE WHEN tipo='Entrada' THEN valor ELSE -valor END),0) AS t
                                       FROM transacoes WHERE cong_id=? AND ano=? AND livro=? AND mes IN ({ma})''',
                                    (cid, ano, lv, *anteriores)).fetchone()['t']
            r = conn.execute(f'''SELECT COALESCE(SUM(CASE WHEN tipo='Entrada' THEN valor ELSE 0 END),0) AS e,
                                       COALESCE(SUM(CASE WHEN tipo='Saída' THEN valor ELSE 0 END),0) AS s
                                FROM transacoes WHERE cong_id=? AND ano=? AND livro=? AND mes IN ({mk})''',
                             (cid, ano, lv, *meses_sel)).fetchone()
            livros.append({'livro': lv, 'nome': LIVRO_NOME[lv], 'anterior': ant, 'e': r['e'], 's': r['s'],
                           'final': ant + r['e'] - r['s']})

        def por_item(tipo):
            return [dict(x) for x in conn.execute(
                f'''SELECT livro, item, SUM(valor) AS t FROM transacoes WHERE cong_id=? AND ano=? AND tipo=? AND {real}
                    AND mes IN ({mk}) GROUP BY livro, item ORDER BY t DESC''', (cid, ano, tipo, *meses_sel)).fetchall()]
        entradas, saidas = por_item('Entrada'), por_item('Saída')
        lm = liquidacao_por_mes(conn, cid, ano, meses_sel)
        diz = {k: round(sum(x[k] for x in lm), 2) for k in ('bruto', 'nac', 'fl', 'liq')}
        mensal, acum = [], saldo_ano_ant
        for m in MESES:
            r = conn.execute(f'''SELECT COALESCE(SUM(CASE WHEN tipo='Entrada' THEN valor ELSE 0 END),0) AS e,
                                       COALESCE(SUM(CASE WHEN tipo='Saída' THEN valor ELSE 0 END),0) AS s
                                FROM transacoes WHERE cong_id=? AND ano=? AND mes=? AND {real}''', (cid, ano, m)).fetchone()
            d = conn.execute('SELECT COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? AND mes=?',
                             (cid, ano, m)).fetchone()['t']
            acum += r['e'] - r['s']
            mensal.append({'mes': m[:3].capitalize(), 'e': round(r['e'], 2), 's': round(r['s'], 2),
                           'd': round(d, 2), 'saldo': round(acum, 2)})
        orc = {(o['item'], o['tipo']): o['orcam_ano'] for o in
               conn.execute('SELECT item, tipo, orcam_ano FROM orcamento WHERE cong_id=? AND ano=?', (cid, ano)).fetchall()}
        cong = conn.execute('SELECT * FROM congregacoes WHERE id=?', (cid,)).fetchone()
    tot_e = sum(x['t'] for x in entradas)
    tot_s = sum(x['t'] for x in saidas)
    orc_vs = []
    for tipo, lista in (('Entrada', entradas), ('Saída', saidas)):
        reais = {}
        for x in lista:
            reais[x['item']] = reais.get(x['item'], 0) + x['t']
        if tipo == 'Entrada' and diz['bruto']:
            reais['Dízimo bruto do mês'] = reais.get('Dízimo bruto do mês', 0) + diz['bruto']
        for (item, t), v in orc.items():
            if t == tipo and v:
                reais.setdefault(item, 0)
        for item, v in reais.items():
            o = orc.get((item, tipo), 0) or 0
            if o:
                orc_vs.append({'tipo': tipo, 'item': item, 'orcado': o, 'real': v})
    return render_template('balanco.html', cfg=cfg, cong=cong, ano=ano, mes=mes, anos=ANOS, livros=livros,
                           entradas=entradas, saidas=saidas, tot_e=tot_e, tot_s=tot_s, diz=diz,
                           mensal=mensal, mensal_json=json.dumps(mensal), orc_vs=orc_vs, livro_nome=LIVRO_NOME,
                           periodo_txt=(f'{MESES[mes - 1].capitalize()} de {ano}' if mes else f'Ano de {ano}'))


@app.route('/lancamentos/<int:tid>/editar', methods=['GET', 'POST'])
@cong_required
def editar_lancamento(tid):
    cfg = get_cfg()
    cid = get_cong_id()
    with get_db() as conn:
        t = conn.execute('SELECT * FROM transacoes WHERE id=? AND cong_id=?', (tid, cid)).fetchone()
        if not t or t.get('origem'):
            flash('Este lançamento não pode ser editado aqui.', 'danger')
            return redirect(url_for('lancamentos'))
        if request.method == 'POST':
            if not pode_editar():
                abort(403)
            try:
                livro, tipo, item = request.form['livro'], request.form['tipo'], request.form['item']
                antigo_ok = item == t['item'] and livro == t['livro'] and tipo == t['tipo']
                if livro not in CATEGORIAS or tipo not in ('Entrada', 'Saída') or (
                        item not in CATEGORIAS[livro][tipo] and not antigo_ok):
                    raise ValueError('Escolha o livro, o tipo e o item da lista.')
                valor = parse_valor(request.form['valor'], minimo=minimo_do_item(item))
                mes, ano = request.form['mes'], int(request.form['ano'])
                if mes not in MESES:
                    raise ValueError('Mês inválido.')
                data_reg, avisos_data = validar_data(request.form.get('data_registro', ''), ano, mes)
            except (ValueError, KeyError) as e:
                flash(str(e) or 'Confira os campos.', 'danger')
                return redirect(url_for('editar_lancamento', tid=tid))
            if mes_travado(conn, cid, t['ano'], t['mes']) or mes_travado(conn, cid, ano, mes):
                flash('O mês está fechado. Peça ao pastor para reabrir antes de corrigir.', 'danger')
                return redirect(url_for('lancamentos', ano=t['ano']))
            novo = dict(livro=livro, tipo=tipo, item=item, valor=valor, mes=mes, ano=ano,
                        data_registro=data_reg, obs=request.form.get('obs', '')[:300],
                        pessoa=request.form.get('pessoa', '').strip()[:120] or None)
            conn.execute('''UPDATE transacoes SET livro=?,tipo=?,item=?,valor=?,mes=?,ano=?,data_registro=?,obs=?,pessoa=?
                            WHERE id=? AND cong_id=?''', (*novo.values(), tid, cid))
            auditar(conn, 'lancamento.editar', f'Lançamento #{tid}', antes=dict(t), depois=novo)
            flash('Lançamento atualizado. A alteração ficou registrada no histórico.', 'success')
            for a in avisos_data:
                flash(a, 'warning')
            return redirect(url_for('lancamentos', ano=ano))
    return render_template('editar_lancamento.html', cfg=cfg, t=t, categorias=CATEGORIAS, meses=MESES,
                           anos=ANOS, livros=LIVROS, livros_labels=LIVROS_LABELS)


@app.route('/lancamentos/<int:tid>/deletar', methods=['POST'])
@papel_required('tesoureiro')
def deletar_lancamento(tid):
    cid = get_cong_id()
    with get_db() as conn:
        t = conn.execute('SELECT * FROM transacoes WHERE id=? AND cong_id=?', (tid, cid)).fetchone()
        if not t:
            abort(404)
        if t.get('origem'):
            flash('Lançamentos gerados pelo fechamento só saem reabrindo o mês.', 'danger')
        elif mes_travado(conn, cid, t['ano'], t['mes']):
            flash('O mês está fechado. Peça ao pastor para reabrir antes de excluir.', 'danger')
        else:
            conn.execute('DELETE FROM anexos WHERE transacao_id=?', (tid,))
            conn.execute('DELETE FROM transacoes WHERE id=? AND cong_id=?', (tid, cid))
            auditar(conn, 'lancamento.excluir', f'Lançamento #{tid}', antes=dict(t))
            flash('Lançamento excluído. A exclusão ficou registrada no histórico.', 'warning')
    return redirect(url_for('lancamentos', ano=t['ano']))


@app.route('/lancamentos/<int:tid>/anexo', methods=['GET', 'POST'])
@cong_required
def anexo_lancamento(tid):
    cid = get_cong_id()
    with get_db() as conn:
        t = conn.execute('SELECT * FROM transacoes WHERE id=? AND cong_id=?', (tid, cid)).fetchone()
        if not t:
            abort(404)
        if request.method == 'POST':
            if not pode_editar():
                abort(403)
            try:
                anexo = _ler_anexo('anexo')
                if not anexo:
                    raise ValueError('Escolha um arquivo.')
            except ValueError as e:
                flash(str(e), 'danger')
                return redirect(url_for('lancamentos', ano=t['ano'], mes=t['mes']))
            conn.execute('INSERT INTO anexos (transacao_id, nome, tipo, dados) VALUES (?,?,?,?)',
                         (tid, anexo['nome'], anexo['tipo'], anexo['dados']))
            auditar(conn, 'lancamento.anexo', f"Comprovante anexado ao lançamento #{tid}")
            flash('Comprovante anexado.', 'success')
            if request.form.get('voltar') == 'lancar':
                return redirect(url_for('lancar', tipo=t['tipo']))
            if request.form.get('voltar') == 'pendentes':
                return redirect(url_for('lancamentos', ano=t['ano'], sem_comprovante=1))
            return redirect(url_for('lancamentos', ano=t['ano'], mes=t['mes']))
        a = conn.execute('SELECT * FROM anexos WHERE transacao_id=? ORDER BY id DESC', (tid,)).fetchone()
    if not a:
        abort(404)
    return send_file(io.BytesIO(db.blob(a['dados'])), mimetype=a['tipo'], download_name=a['nome'] or 'comprovante')


# ═════════════════════════════════════════════
#  DÍZIMOS
# ═════════════════════════════════════════════
def nivelacao_vigente(conn, cid, ano):
    """Se a carta do ano anterior tinha nivelação (para a trava da escada). None = sem carta."""
    r = conn.execute('SELECT nivelacao FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano - 1)).fetchone()
    return None if not r else bool(r['nivelacao'])


def principal_de(conn, cid):
    """Nome da congregação do pastor titular, quando esta é de um pastor auxiliar."""
    r = conn.execute('SELECT p.nome FROM congregacoes c JOIN congregacoes p ON p.id=c.vinculo_id WHERE c.id=?', (cid,)).fetchone()
    return r['nome'] if r else ''


def compromisso_de(conn, cid, ano):
    c = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
    if not c:
        return None
    return {'categoria': c['categoria'], 'nivelacao': bool(c['nivelacao']),
            'fundo_local_pct': int(c['fundo_local_pct']), 'betel': bool(c['betel']),
            'confirmado': bool(c['confirmado_em']), 'id': c['id'],
            'pct_nacional': float(c['pct_nacional']) if c['pct_nacional'] else None,
            'salario_minimo': float(c['salario_minimo'] or 0), 'media': float(c['media'] or 0),
            'principal': principal_de(conn, cid)}


DEPOSITOS = {'congregacao': 'Conta da congregação', 'dinheiro': 'Dinheiro (depositar na conta da congregação na semana)',
             'pastor': 'Conta pessoal do pastor (precisa transferir para a congregação)'}
app.jinja_env.globals['DEPOSITOS'] = DEPOSITOS


def totais_mensais(conn, cid, ano):
    """Dízimo bruto de cada mês do ano (janeiro a dezembro)."""
    tot = {r['mes']: float(r['t']) for r in conn.execute(
        'SELECT mes, COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? GROUP BY mes', (cid, ano)).fetchall()}
    return [tot.get(m, 0.0) for m in MESES]


def comp_do_mes(comp, totais, mes_idx):
    """Escada 2027: teto de 10 SM MENSAL (decisão de 28/11/2026, revisada): cada mês se calcula sozinho,
    sem crédito nem dívida de outros meses. (O cálculo acumulado existe em regras.py, mas não é usado.)"""
    return comp


def liquidacao_por_mes(conn, cid, ano, meses=None):
    """Liquidação oficial de cada mês: o total do mês dividido uma vez (igual ao fechamento)."""
    comp = compromisso_de(conn, cid, ano) or {'categoria': 'nova', 'nivelacao': False, 'fundo_local_pct': 0, 'betel': False}
    totais = totais_mensais(conn, cid, ano)
    out = []
    for m in (meses or MESES):
        bruto = totais[R.mes_num(m) - 1]
        if not bruto:
            continue
        liq = R.liquidar_dizimo(bruto, comp_do_mes(comp, totais, R.mes_num(m)), regras_em(conn, f'{ano}-{R.mes_num(m):02d}-01'))
        out.append({'mes': m, 'bruto': liq['bruto'], 'dd': liq['dd'], 'niv': liq['niv'], 'betel': liq['betel'],
                    'nac': round(liq['nac'], 2), 'fl': liq['fundo_local'], 'liq': liq['liquido']})
    return out


@app.route('/dizimos', methods=['GET', 'POST'])
@cong_required
def dizimos():
    cfg = get_cfg()
    cid = get_cong_id()
    ano_sel = ano_arg(cfg.get('ano_atual', datetime.now().year))
    if request.method == 'POST':
        if not pode_editar():
            abort(403)
        try:
            bruto = parse_valor(request.form['dizimo_bruto'], minimo=VALOR_MINIMO)
            mes, ano = request.form['mes'], int(request.form['ano'])
            if mes not in MESES:
                raise ValueError('Escolha o mês do dízimo.')
            data_reg, avisos_data = validar_data(request.form.get('data_registro') or date.today().strftime('%d/%m/%Y'),
                                                 ano, mes)
        except (ValueError, KeyError) as e:
            flash(str(e) if str(e) else 'Informe o valor e o mês do dízimo.', 'danger')
            return redirect(url_for('dizimos', ano=ano_sel))
        bloqueio = exigir_cadastro(ano)
        if bloqueio:
            return bloqueio
        with get_db() as conn:
            if mes_travado(conn, cid, ano, mes):
                flash(f'{mes.capitalize()}/{ano} já foi fechado. Peça ao pastor para reabrir o mês.', 'danger')
                return redirect(url_for('dizimos', ano=ano))
            comp = compromisso_de(conn, cid, ano) or {'categoria': 'nova', 'nivelacao': False, 'fundo_local_pct': 0, 'betel': False}
            reg = regras_em(conn, f'{ano}-{R.mes_num(mes):02d}-01')
            liq = R.liquidar_dizimo(bruto, comp, reg)
            dep = request.form.get('deposito') if request.form.get('deposito') in DEPOSITOS else 'congregacao'
            conn.insert('''INSERT INTO dizimos (cong_id,dizimo_bruto,pct_nacional,pct_fundo_local,valor_nacional,
                           valor_fundo_local,valor_liquido,mes,ano,data_registro,obs,usuario_id,deposito)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                        (cid, bruto, (comp['pct_nacional'] / 100) if comp.get('pct_nacional') else
                         reg['pct_dizimo_dizimos'] + (reg['pct_nivelacao'] if comp['nivelacao'] else 0),
                         comp['fundo_local_pct'] / 100, liq['nac'], liq['fundo_local'],
                         liq['liquido'], mes, ano, data_reg,
                         request.form.get('obs', '')[:300], session['user_id'], dep))
        flash(f'Dízimo de {fmt_brl(bruto)} registrado em {mes}.', 'success')
        if dep == 'pastor':
            flash('Este dízimo entrou na conta pessoal do pastor. Transfira o valor para a conta da congregação e guarde o '
                  'comprovante: a Tesouraria Nacional vai ver este aviso no fechamento do mês.', 'warning')
        for a in avisos_data:
            flash(a, 'warning')
        return redirect(url_for('dizimos', ano=ano))

    if pode_editar():
        bloqueio = exigir_cadastro(ano_sel)
        if bloqueio:
            return bloqueio
    with get_db() as conn:
        historico = conn.execute(f'SELECT * FROM dizimos WHERE cong_id=? AND ano=? ORDER BY {MES_ORDEM}, id',
                                 (cid, ano_sel)).fetchall()
        comp = compromisso_de(conn, cid, ano_sel)
        reg = regras_em(conn, f'{ano_sel}-12-31')
        por_mes = liquidacao_por_mes(conn, cid, ano_sel)
    return render_template('dizimos.html', cfg=cfg, meses=MESES, anos=ANOS, ano_sel=ano_sel,
                           historico=historico, comp=comp, reg=reg, por_mes=por_mes)


@app.route('/dizimos/<int:did>/deletar', methods=['POST'])
@papel_required('tesoureiro')
def deletar_dizimo(did):
    cid = get_cong_id()
    with get_db() as conn:
        d = conn.execute('SELECT * FROM dizimos WHERE id=? AND cong_id=?', (did, cid)).fetchone()
        if not d:
            abort(404)
        if mes_travado(conn, cid, d['ano'], d['mes']):
            flash('O mês está fechado. Peça ao pastor para reabrir antes de excluir.', 'danger')
        else:
            conn.execute('DELETE FROM dizimos WHERE id=? AND cong_id=?', (did, cid))
            auditar(conn, 'dizimo.excluir', f'Dízimo #{did}', antes=dict(d))
            flash('Registro excluído. A exclusão ficou registrada no histórico.', 'warning')
    return redirect(url_for('dizimos', ano=d['ano']))


# ═════════════════════════════════════════════
#  FECHAMENTO DO MÊS
# ═════════════════════════════════════════════
def calcular_mes(conn, cid, ano, mes):
    nome = MESES[mes - 1]
    bruto = conn.execute('SELECT COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? AND mes=?',
                         (cid, ano, nome)).fetchone()['t']
    envios = {r['item']: r['t'] for r in conn.execute(
        '''SELECT item, SUM(valor) AS t FROM transacoes WHERE cong_id=? AND ano=? AND mes=? AND livro='Envios'
           AND tipo='Entrada' AND origem IS NULL GROUP BY item''', (cid, ano, nome)).fetchall()}
    comp = compromisso_de(conn, cid, ano)
    reg = regras_em(conn, f'{ano}-{mes:02d}-01')
    if not comp:
        return None, reg
    calc = R.fechar_mes(float(bruto), comp_do_mes(comp, totais_mensais(conn, cid, ano), mes), envios, reg, mes)
    no_pastor = conn.execute("SELECT COUNT(*) AS n, COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? AND mes=? "
                             "AND deposito='pastor'", (cid, ano, nome)).fetchone()
    if no_pastor['n']:
        calc['avisos'].append(f"{no_pastor['n']} dízimo(s), total de {fmt_brl(float(no_pastor['t']))}, entraram na conta pessoal do pastor: "
                              "transferir para a conta da congregação e anexar o comprovante.")
    sem = R.MESES_SEMESTRAIS.get(mes)
    if sem:
        periodo = [MESES[m - 1] for m in range(R.INICIO_SEMESTRAL[sem], mes + 1)]
        marcas = ','.join('?' * len(periodo))
        feitos = {}
        for chave, (_, itens) in R.SEMESTRAIS.items():
            t = conn.execute(f"""SELECT COALESCE(SUM(valor),0) AS t FROM transacoes WHERE cong_id=? AND ano=?
                                 AND livro='Envios' AND tipo='Entrada' AND origem IS NULL AND item=? AND mes IN ({marcas})""",
                             (cid, ano, itens[sem], *periodo)).fetchone()['t']
            feitos[chave] = (t or 0) > 0
        calc['lembretes'] = R.lembretes_semestrais(mes, feitos)
    return calc, reg


def _lancar_fechamento(conn, cid, f_id, ano, mes, calc):
    """Gera os lançamentos de saída do mês fechado (envios, fundo local, sustento)."""
    nome = MESES[mes - 1]
    origem = f'fechamento:{f_id}'
    liq = calc['liquidacao']
    hoje = datetime.now().strftime('%d/%m/%Y')
    linhas = []
    if liq['bruto']:
        linhas.append(('LiqDízimos', 'Entrada', 'Dízimo bruto do mês', liq['bruto'], 0))
    for chave, rotulo in (('dd', 'Envio Dízimo dos Dízimos 10%'), ('niv', 'Envio Nivelação 5%'), ('betel', 'Envio Betel 4%')):
        if liq[chave]:
            linhas.append(('LiqDízimos', 'Saída', rotulo, liq[chave], 0))
    if liq['fundo_local']:
        linhas.append(('LiqDízimos', 'Saída', 'Aporte ao fundo local', liq['fundo_local'], 1))
        linhas.append(('FundoLocal', 'Entrada', 'Aporte da liquidação de dízimos', liq['fundo_local'], 1))
    if liq['liquido']:
        linhas.append(('LiqDízimos', 'Saída', 'Sustento pastoral', liq['liquido'], 0))
    for l in calc['nacional'] + calc['distrital']:
        if l['chave'] in ('dd', 'nivelacao', 'betel') or not l['valor']:
            continue
        linhas.append(('Envios', 'Saída', 'Envio: ' + l['rotulo'], l['valor'], 0))
    for livro, tipo, item, valor, transf in linhas:
        conn.execute('''INSERT INTO transacoes (cong_id,livro,tipo,item,valor,mes,ano,data_registro,obs,origem,transferencia,usuario_id)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
                     (cid, livro, tipo, item, valor, nome, ano, hoje, 'Gerado pelo fechamento do mês',
                      origem, transf, session.get('user_id')))


@app.route('/fechamento')
@cong_required
def fechamento():
    cfg = get_cfg()
    cid = get_cong_id()
    hoje = date.today()
    ano = ano_arg(cfg.get('ano_atual', hoje.year))
    padrao_mes = hoje.month - 1 if hoje.month > 1 else 12
    mes = mes_arg(padrao_mes)
    if not 1 <= mes <= 12:
        abort(400)
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE cong_id=? AND ano=? AND mes=?', (cid, ano, mes)).fetchone()
        if f:
            calc = json.loads(f['calculo'])
            reg = regras_em(conn, f'{ano}-{mes:02d}-01')
        else:
            calc, reg = calcular_mes(conn, cid, ano, mes)
        comp = compromisso_de(conn, cid, ano)
        dev = conn.execute('SELECT value FROM config WHERE cong_id=? AND key=?', (cid, f'devolvido_{ano}_{mes}')).fetchone()
        devolucao = json.loads(dev['value']) if dev and not f else None
        status_ano = {r['mes']: r['status'] for r in
                      conn.execute('SELECT mes, status FROM fechamentos WHERE cong_id=? AND ano=?', (cid, ano)).fetchall()}
    limite = R.prazo_envio(ano, mes, int(reg.get('prazo_dia', 5)))
    return render_template('fechamento.html', cfg=cfg, ano=ano, mes=mes, anos=ANOS, f=f, calc=calc, comp=comp,
                           limite=limite, status_ano=status_ano, nacional=config_nacional(), devolucao=devolucao)


@app.route('/fechamento/fechar', methods=['POST'])
@papel_required('tesoureiro')
def fechamento_fechar():
    cid = get_cong_id()
    ano, mes = int(request.form['ano']), int(request.form['mes'])
    with get_db() as conn:
        if conn.execute('SELECT 1 FROM fechamentos WHERE cong_id=? AND ano=? AND mes=?', (cid, ano, mes)).fetchone():
            flash('Este mês já está fechado.', 'warning')
            return redirect(url_for('fechamento', ano=ano, mes=mes))
        calc, _ = calcular_mes(conn, cid, ano, mes)
        if not calc:
            flash(f'Falta a classificação de {ano}. Complete o 1º Cadastro da congregação (dízimos do ano anterior) antes de fechar o mês.', 'danger')
            return redirect(url_for('fechamento', ano=ano, mes=mes))
        # sem esperar aprovação: o tesoureiro fecha e já deposita; o pastor acompanha e pode reabrir
        fid = conn.insert('INSERT INTO fechamentos (cong_id, ano, mes, status, calculo, total, fechado_por) VALUES (?,?,?,?,?,?,?)',
                          (cid, ano, mes, 'aprovado', json.dumps(calc, ensure_ascii=False), calc['total'], session['user_id']))
        conn.execute('UPDATE fechamentos SET aprovado_por=?, aprovado_em=CURRENT_TIMESTAMP WHERE id=?', (session['user_id'], fid))
        conn.execute('DELETE FROM config WHERE cong_id=? AND key=?', (cid, f'devolvido_{ano}_{mes}'))
        auditar(conn, 'fechamento.fechar', f'{MESES[mes - 1]}/{ano}', depois={'total': calc['total']})
    flash('Mês fechado. Agora deposite o valor e anexe o comprovante aqui mesmo: a Tesouraria Nacional recebe na hora, '
          'sem precisar mandar por WhatsApp.', 'success')
    return redirect(url_for('fechamento', ano=ano, mes=mes))


@app.route('/fechamento/<int:fid>/aprovar', methods=['POST'])
@papel_required('pastor')
def fechamento_aprovar(fid):
    cid = get_cong_id()
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=? AND cong_id=?', (fid, cid)).fetchone()
        if not f or f['status'] != 'fechado':
            abort(400)
        conn.execute("UPDATE fechamentos SET status='aprovado', aprovado_por=?, aprovado_em=CURRENT_TIMESTAMP WHERE id=?",
                     (session['user_id'], fid))
        auditar(conn, 'fechamento.aprovar', f"{MESES[f['mes'] - 1]}/{f['ano']}")
    flash('Relatório aprovado. O tesoureiro já pode depositar e anexar o comprovante.', 'success')
    return redirect(url_for('fechamento', ano=f['ano'], mes=f['mes']))


@app.route('/fechamento/<int:fid>/comprovante', methods=['POST'])
@papel_required('tesoureiro')
def fechamento_comprovante(fid):
    cid = get_cong_id()
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=? AND cong_id=?', (fid, cid)).fetchone()
        if not f or f['status'] not in ('fechado', 'aprovado'):
            abort(400)
        try:
            valor = parse_valor(request.form['valor'], minimo=0.01)
            data_dep = date.fromisoformat(request.form['data'])
            if data_dep > date.today() or data_dep.year < date.today().year - 1:
                raise ValueError('Confira a data do depósito: não pode ser no futuro.')
            anexo = _ler_anexo('arquivo')
            if not anexo:
                raise ValueError('Anexe o comprovante do banco.')
        except (ValueError, KeyError) as e:
            flash(str(e) or 'Informe o valor, a data e o arquivo do comprovante.', 'danger')
            return redirect(url_for('fechamento', ano=f['ano'], mes=f['mes']))
        if abs(valor - f['total']) >= 0.005:
            flash(f"O comprovante ({fmt_brl(valor)}) não confere com o relatório ({fmt_brl(f['total'])}). "
                  f"Diferença de {fmt_brl(valor - f['total'])}. Corrija o depósito ou peça ao pastor para reabrir o mês.", 'danger')
            return redirect(url_for('fechamento', ano=f['ano'], mes=f['mes']))
        conn.execute('''UPDATE fechamentos SET status='enviado', comprovante_valor=?, comprovante_data=?,
                        comprovante_arquivo=?, comprovante_nome=?, comprovante_tipo=?, enviado_por=?,
                        enviado_em=CURRENT_TIMESTAMP WHERE id=?''',
                     (valor, data_dep.isoformat(), anexo['dados'], anexo['nome'], anexo['tipo'], session['user_id'], fid))
        _lancar_fechamento(conn, cid, fid, f['ano'], f['mes'], json.loads(f['calculo']))
        auditar(conn, 'fechamento.comprovante', f"{MESES[f['mes'] - 1]}/{f['ano']}", depois={'valor': valor, 'data': data_dep})
        reg = regras_em(conn)
    limite = R.prazo_envio(f['ano'], f['mes'], int(reg.get('prazo_dia', 5)))
    if data_dep > limite:
        flash(f'Comprovante confere e o mês está travado. Atenção: o depósito saiu depois do prazo de {limite:%d/%m}.', 'warning')
    else:
        flash('Comprovante confere. O mês está travado e o envio foi registrado.', 'success')
    return redirect(url_for('fechamento', ano=f['ano'], mes=f['mes']))


@app.route('/fechamento/<int:fid>/reabrir', methods=['POST'])
@papel_required('pastor')
def fechamento_reabrir(fid):
    cid = get_cong_id()
    motivo = request.form.get('motivo', '').strip()
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=? AND cong_id=?', (fid, cid)).fetchone()
        if not f:
            abort(404)
        if f['status'] == 'recebido':
            flash('A nacional já confirmou o recebimento deste mês. Para corrigir, fale com a Tesouraria Nacional.', 'danger')
            return redirect(url_for('fechamento', ano=f['ano'], mes=f['mes']))
        if len(motivo) < 5:
            flash('Escreva o motivo da reabertura.', 'danger')
            return redirect(url_for('fechamento', ano=f['ano'], mes=f['mes']))
        conn.execute('DELETE FROM transacoes WHERE cong_id=? AND origem=?', (cid, f'fechamento:{fid}'))
        conn.execute('DELETE FROM fechamentos WHERE id=?', (fid,))
        antes = {k: v for k, v in f.items() if k != 'comprovante_arquivo'}
        auditar(conn, 'fechamento.reabrir', f"{MESES[f['mes'] - 1]}/{f['ano']} — motivo: {motivo}", antes=antes)
    flash('Mês reaberto. O motivo ficou registrado no histórico.', 'warning')
    return redirect(url_for('fechamento', ano=f['ano'], mes=f['mes']))


def _pode_ver_fechamento(f):
    return session.get('papel') in ('admin', 'supervisor') or f['cong_id'] == session.get('cong_id')


@app.route('/fechamento/<int:fid>/relatorio')
@login_required
def fechamento_relatorio(fid):
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=?', (fid,)).fetchone()
        if not f or not _pode_ver_fechamento(f):
            abort(404)
        cfg = {r['key']: r['value'] for r in conn.execute('SELECT key, value FROM config WHERE cong_id=?', (f['cong_id'],)).fetchall()}
        cong = conn.execute('SELECT * FROM congregacoes WHERE id=?', (f['cong_id'],)).fetchone()
    return render_template('relatorio_economico.html', f=f, calc=json.loads(f['calculo']), cfg=cfg, cong=cong,
                           nacional=config_nacional())


@app.route('/fechamento/<int:fid>/comprovante.arquivo')
@login_required
def fechamento_arquivo(fid):
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=?', (fid,)).fetchone()
    if not f or not _pode_ver_fechamento(f) or not f['comprovante_arquivo']:
        abort(404)
    return send_file(io.BytesIO(db.blob(f['comprovante_arquivo'])), mimetype=f['comprovante_tipo'],
                     download_name=f['comprovante_nome'] or 'comprovante')


# ═════════════════════════════════════════════
#  CARTA ANUAL (visão da congregação)
# ═════════════════════════════════════════════
def _carta_ctx(conn, cid, ano):
    c = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
    if not c:
        return None
    dados = {'categoria': c['categoria'], 'nivelacao': bool(c['nivelacao']), 'fundo_local_pct': c['fundo_local_pct'],
             'betel': bool(c['betel']), 'meses': c['meses'], 'media': c['media'],
             'pct_nacional': float(c['pct_nacional']) if c['pct_nacional'] else None, 'principal': principal_de(conn, cid)}
    cong = conn.execute('SELECT nome FROM congregacoes WHERE id=?', (cid,)).fetchone()
    p1, p2 = R.texto_carta(cong['nome'], ano, dados)
    conf = None
    if c['confirmado_por']:
        conf = conn.execute('SELECT nome FROM usuarios WHERE id=?', (c['confirmado_por'],)).fetchone()
    return {'c': c, 'p1': p1, 'p2': p2, 'lista': R.lista_compromissos(dados), 'cong_nome': cong['nome'],
            'confirmado_nome': conf['nome'] if conf else None}


@app.route('/carta')
@cong_required
def carta():
    cfg = get_cfg()
    cid = get_cong_id()
    ano = ano_arg(cfg.get('ano_atual', datetime.now().year))
    with get_db() as conn:
        ctx_c = _carta_ctx(conn, cid, ano)
    return render_template('carta.html', cfg=cfg, ano=ano, anos=ANOS, carta=ctx_c, nacional=config_nacional())


@app.route('/carta/<int:ano>/confirmar', methods=['POST'])
@papel_required('pastor')
def carta_confirmar(ano):
    cid = get_cong_id()
    with get_db() as conn:
        conn.execute('UPDATE compromissos SET confirmado_por=?, confirmado_em=CURRENT_TIMESTAMP WHERE cong_id=? AND ano=?',
                     (session['user_id'], cid, ano))
        auditar(conn, 'carta.confirmar', f'Carta anual {ano}')
    flash(f'Carta de {ano} confirmada.', 'success')
    return redirect(url_for('carta', ano=ano))


# ═════════════════════════════════════════════
#  ORÇAMENTO
# ═════════════════════════════════════════════
@app.route('/orcamento', methods=['GET', 'POST'])
@cong_required
def orcamento():
    cfg = get_cfg()
    cid = get_cong_id()
    ano_sel = ano_arg(cfg.get('ano_atual', datetime.now().year))
    if request.method == 'POST':
        if not (tem_papel('tesoureiro') or tem_papel('pastor')):
            abort(403)
        items = request.form.getlist('item[]')
        tipos = request.form.getlist('tipo[]')
        anos_f = request.form.getlist('ano[]')
        orcam_anos = request.form.getlist('orcam_ano[]')
        orcam_meses = request.form.getlist('orcam_mes[]')
        obs_list = request.form.getlist('obs[]')
        try:
            linhas = []
            for i in range(len(items)):
                if not items[i]:
                    continue
                a = parse_valor(orcam_anos[i]) if i < len(orcam_anos) and orcam_anos[i].strip() else 0.0
                m = parse_valor(orcam_meses[i]) if i < len(orcam_meses) and orcam_meses[i].strip() else 0.0
                if a and not m:
                    m = round(a / 12, 2)
                elif m and not a:
                    a = round(m * 12, 2)
                linhas.append((items[i], tipos[i], a, m, obs_list[i] if i < len(obs_list) else '',
                               int(anos_f[i]) if i < len(anos_f) else ano_sel))
        except ValueError:
            flash('Confira os valores do orçamento: use só números, como 84.000,00.', 'danger')
            return redirect(url_for('orcamento', ano=ano_sel, aba='definir'))
        with get_db() as conn:
            for item, tipo, a, m, obs, ano_l in linhas:
                if not a and not m:   # linha vazia: não guarda (e apaga se existia)
                    conn.execute('DELETE FROM orcamento WHERE cong_id=? AND item=? AND tipo=? AND ano=?', (cid, item, tipo, ano_l))
                    continue
                conn.execute('''INSERT INTO orcamento (cong_id,item,tipo,orcam_ano,orcam_mes,observacao,ano)
                    VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT (cong_id,item,tipo,ano) DO UPDATE SET
                        orcam_ano=excluded.orcam_ano, orcam_mes=excluded.orcam_mes, observacao=excluded.observacao''',
                             (cid, item, tipo, a, m, obs, ano_l))
        flash('Orçamento salvo. Onde você deixou o mensal em branco, ele foi calculado (anual ÷ 12).', 'success')
        return redirect(url_for('orcamento', ano=ano_sel))

    with get_db() as conn:
        orc_rows = conn.execute('SELECT * FROM orcamento WHERE cong_id=? AND ano=?', (cid, ano_sel)).fetchall()
        orc_map = {(r['item'], r['tipo']): r for r in orc_rows}
        reais = {(r['item'], r['tipo']): r['t'] for r in conn.execute(
            '''SELECT item, tipo, SUM(valor) AS t FROM transacoes WHERE cong_id=? AND ano=?
               AND COALESCE(transferencia,0)=0 GROUP BY item, tipo''', (cid, ano_sel)).fetchall()}
        reais[('Dízimo bruto do mês', 'Entrada')] = float(conn.execute(
            'SELECT COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=?', (cid, ano_sel)).fetchone()['t'])
    todos_e = sorted(set(i for _, its in ORC_GRUPOS['Entrada'] for i in its))
    todos_s = sorted(set(i for _, its in ORC_GRUPOS['Saída'] for i in its))

    def comparativo(itens, tipo):
        result = []
        for item in itens:
            real = reais.get((item, tipo), 0) or 0
            orc = orc_map.get((item, tipo))
            orcado = orc['orcam_ano'] if orc else 0
            if real > 0 or orcado > 0:
                pct = round(real / orcado * 100, 1) if orcado > 0 else 0
                result.append({'item': item, 'orcado': orcado, 'real': real, 'pct': pct})
        return result

    return render_template('orcamento.html', cfg=cfg, ano_sel=ano_sel, anos=ANOS, categorias=CATEGORIAS, livros=LIVROS,
                           aba=request.args.get('aba', ''),
                           orc_grupos=ORC_GRUPOS,
                           comparativo_e=comparativo(todos_e, 'Entrada'), comparativo_s=comparativo(todos_s, 'Saída'),
                           orc_map={k: dict(v) for k, v in orc_map.items()})


# ═════════════════════════════════════════════
#  RELATÓRIOS
# ═════════════════════════════════════════════
@app.route('/relatorio')
@cong_required
def relatorio():
    """Relatório com filtros. Busca em item, pessoa e observação, sem diferenciar maiúsculas nem acentos.
    Todos os quadros (lista, totais, por mês e por livro) usam exatamente os mesmos filtros."""
    cfg = get_cfg()
    cid = get_cong_id()
    ano_sel = ano_arg(cfg.get('ano_atual', datetime.now().year))
    livro_sel = request.args.get('livro', '')
    tipo_sel = request.args.get('tipo', '')
    item_sel = request.args.get('item', '').strip()
    mes_sel = request.args.get('mes', '')
    with get_db() as conn:
        q = 'SELECT * FROM transacoes WHERE cong_id=? AND ano=? AND COALESCE(transferencia,0)=0'
        p = [cid, ano_sel]
        if livro_sel in LIVROS:
            q += ' AND livro=?'; p.append(livro_sel)
        if tipo_sel in ('Entrada', 'Saída'):
            q += ' AND tipo=?'; p.append(tipo_sel)
        if mes_sel in MESES:
            q += ' AND mes=?'; p.append(mes_sel)
        q += f' ORDER BY {MES_ORDEM}, id'
        lista = conn.execute(q, p).fetchall()
        items_disp = conn.execute('SELECT DISTINCT item FROM transacoes WHERE cong_id=? AND ano=? ORDER BY item',
                                  (cid, ano_sel)).fetchall()
    if item_sel:
        termos = sem_acento(item_sel).split()
        lista = [t for t in lista
                 if all(x in sem_acento(f"{t['item']} {t.get('pessoa') or ''} {t.get('obs') or ''}") for x in termos)]
    total_e = sum(t['valor'] for t in lista if t['tipo'] == 'Entrada')
    total_s = sum(t['valor'] for t in lista if t['tipo'] == 'Saída')
    superavit = total_e - total_s
    pct = round(superavit / total_e * 100, 2) if total_e > 0 else 0
    resumo_mensal = []
    for mes in MESES:
        e = sum(t['valor'] for t in lista if t['mes'] == mes and t['tipo'] == 'Entrada')
        s_ = sum(t['valor'] for t in lista if t['mes'] == mes and t['tipo'] == 'Saída')
        if e > 0 or s_ > 0:
            resumo_mensal.append({'mes': mes, 'entradas': e, 'saidas': s_, 'saldo': e - s_})
    resumo_livro = []
    for lv in LIVROS:
        e = sum(t['valor'] for t in lista if t['livro'] == lv and t['tipo'] == 'Entrada')
        s_ = sum(t['valor'] for t in lista if t['livro'] == lv and t['tipo'] == 'Saída')
        if e or s_:
            resumo_livro.append({'livro': lv, 'e': e, 's': s_})
    return render_template('relatorio.html', cfg=cfg, anos=ANOS, meses=MESES, livros=LIVROS, livros_labels=LIVROS_LABELS,
        ano_sel=ano_sel, livro_sel=livro_sel, tipo_sel=tipo_sel, item_sel=item_sel, mes_sel=mes_sel, transacoes=lista,
        total_e=total_e, total_s=total_s, superavit=superavit, pct=pct, resumo_mensal=resumo_mensal,
        resumo_livro=resumo_livro, items_disponiveis=items_disp)


# ═════════════════════════════════════════════
#  CONFIGURAÇÕES / CONTA / TUTORIAL
# ═════════════════════════════════════════════
@app.route('/configuracoes', methods=['GET', 'POST'])
@cong_required
def configuracoes():
    """Configurar a congregação: responsáveis (saem nos livros, recibos e relatórios) e porcentagens do ano."""
    cid = get_cong_id()
    papel = session.get('papel')
    pode = tem_papel('tesoureiro') or tem_papel('pastor') or (papel == 'admin' and cid)
    cfg = get_cfg()
    ano = ano_arg(cfg.get('ano_atual') or date.today().year)
    if request.method == 'POST':
        if not pode:
            abort(403)
        acao = request.form.get('acao')
        if acao not in ('dados', 'porcentagens', 'cadastro'):
            abort(400)
        with get_db() as conn:
            if acao in ('dados', 'cadastro'):
                dados = {k: request.form.get(k, '').strip()[:200] for k in
                         ['nome_congregacao', 'nome_pastor', 'nome_tesoureiro', 'nome_auxiliar', 'endereco',
                          'ano_atual', 'saldo_ano_anterior']}
                try:
                    dados['saldo_ano_anterior'] = str(parse_valor(dados['saldo_ano_anterior'] or '0'))
                except ValueError:
                    dados['saldo_ano_anterior'] = '0'
                antes = {r['key']: r['value'] for r in conn.execute('SELECT key, value FROM config WHERE cong_id=?', (cid,)).fetchall()}
                for k, v in dados.items():
                    conn.execute('INSERT INTO config (cong_id, key, value) VALUES (?,?,?) '
                                 'ON CONFLICT (cong_id, key) DO UPDATE SET value=excluded.value', (cid, k, v))
                if dados['nome_congregacao']:
                    conn.execute('UPDATE congregacoes SET nome=? WHERE id=?', (dados['nome_congregacao'], cid))
                    session['cong_nome'] = dados['nome_congregacao']
                auditar(conn, 'config.salvar', 'Responsáveis e dados da congregação', antes=antes, depois=dados)
                if acao == 'dados':
                    flash('Dados salvos. Os nomes já saem nos livros, recibos e no relatório dos envios.', 'success')
            atual = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
            travado_post = bool(atual and atual['confirmado_em']) and papel != 'admin'
            if acao == 'porcentagens' and travado_post:
                flash(f'As porcentagens de {ano} já foram confirmadas pelo pastor. '
                      'Para mudar, fale com a Tesouraria Nacional.', 'danger')
                return redirect(url_for('configuracoes', ano=ano))
            if acao == 'cadastro' and travado_post:
                flash('Cadastro salvo. As porcentagens do ano já estavam confirmadas e não mudaram. '
                      'Os lançamentos estão liberados.', 'success')
            elif acao in ('porcentagens', 'cadastro'):
                vals = []
                for i in range(12):
                    try:
                        vals.append(max(0.0, parse_valor(request.form.get(f'm{i}', '') or '0')))
                    except ValueError:
                        vals.append(0.0)
                sm = regras_em(conn, f'{ano - 1}-12-31')['salario_minimo']
                reg = regras_em(conn, f'{ano}-01-01')
                p = R.carta_anual(vals, sm, reg, nivelacao_vigente(conn, cid, ano))
                conn.execute('INSERT INTO config (cong_id, key, value) VALUES (?,?,?) '
                             'ON CONFLICT (cong_id, key) DO UPDATE SET value=excluded.value',
                             (cid, f'base_carta_{ano}', json.dumps(vals)))
                obs = 'Confirmada pela Tesouraria Nacional' if papel == 'admin' else 'Calculada pelo cadastro da congregação'
                # o pastor confirma; a Tesouraria Nacional (autoridade maior) também confirma ao salvar
                conf_por = session['user_id'] if (tem_papel('pastor') or papel == 'admin') else None
                conn.execute('''INSERT INTO compromissos (cong_id, ano, categoria, nivelacao, fundo_local_pct, betel, media, meses, pct_nacional,
                                salario_minimo, observacao, emitido_por, emitido_em, confirmado_por, confirmado_em)
                                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP,?,?)
                                ON CONFLICT (cong_id, ano) DO UPDATE SET categoria=excluded.categoria, nivelacao=excluded.nivelacao,
                                fundo_local_pct=excluded.fundo_local_pct, betel=excluded.betel, media=excluded.media,
                                meses=excluded.meses, pct_nacional=excluded.pct_nacional, salario_minimo=excluded.salario_minimo, observacao=excluded.observacao,
                                emitido_por=excluded.emitido_por, emitido_em=CURRENT_TIMESTAMP,
                                confirmado_por=excluded.confirmado_por, confirmado_em=excluded.confirmado_em''',
                             (cid, ano, p['categoria'], int(p['nivelacao']), int(p['fundo_local_pct']), int(p['betel']),
                              p['media'], p['meses'], p.get('pct_nacional'), sm, obs, session['user_id'],
                              conf_por, datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S') if conf_por else None))
                auditar(conn, 'porcentagens.calcular', f'Classificação e liquidação {ano}',
                        antes=dict(atual) if atual else None, depois={k: p[k] for k in ('categoria', 'media', 'meses', 'nivelacao', 'fundo_local_pct', 'betel')})
                flash(('Cadastro salvo. ' if acao == 'cadastro' else '') +
                      f'{ano}: {R.CATEGORIAS[p["categoria"]]}, fundo local {p["fundo_local_pct"]}%'
                      f'{", com nivelação" if p["nivelacao"] else ""}{", com Betel" if p["betel"] else ""}.'
                      ' Os lançamentos estão liberados.', 'success')
        return redirect(url_for('configuracoes', ano=ano))

    janela = R.janela_carta(ano)
    with get_db() as conn:
        comp = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
        reg = regras_em(conn, f'{ano}-01-01')
        sm = regras_em(conn, f'{ano - 1}-12-31')['salario_minimo']
        sistema = [float(conn.execute('SELECT COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? AND mes=?',
                                      (cid, a_, MESES[m_ - 1])).fetchone()['t']) for a_, m_ in janela]
    try:
        salvos = json.loads(cfg.get(f'base_carta_{ano}') or '[]')
    except ValueError:
        salvos = []
    base = [sistema[i] or (salvos[i] if i < len(salvos) else 0) for i in range(12)]
    meses_base = [{'rotulo': f'{MESES[m_ - 1][:3].capitalize()}/{a_}', 'valor': base[i], 'do_sistema': bool(sistema[i])}
                  for i, (a_, m_) in enumerate(janela)]
    exemplo = None
    if comp:
        c = {'categoria': comp['categoria'], 'nivelacao': bool(comp['nivelacao']),
             'fundo_local_pct': int(comp['fundo_local_pct']), 'betel': bool(comp['betel'])}
        exemplo = R.liquidar_dizimo(1000, c, reg)
    travado = bool(comp and comp['confirmado_em']) and papel != 'admin'
    link_convite = None
    if tem_papel('pastor') or papel == 'admin':
        with get_db() as conn:
            link_convite = url_for('convite', token=_token_convite(conn, cid), _external=True)
    return render_template('configuracoes.html', cfg=cfg, anos=ANOS, ano=ano, comp=comp, reg=reg, exemplo=exemplo,
                           pode=pode, travado=travado, sm=sm, meses_base=meses_base, link_convite=link_convite)


@app.route('/tutorial')
@login_required
def tutorial():
    return render_template('tutorial.html', cfg=get_cfg())


@app.route('/minha-conta', methods=['GET', 'POST'])
@login_required
def minha_conta():
    cfg = get_cfg()
    if request.method == 'POST':
        atual, nova, conf = request.form['senha_atual'], request.form['nova_senha'], request.form['confirmar_senha']
        with get_db() as conn:
            u = conn.execute('SELECT * FROM usuarios WHERE id=?', (session['user_id'],)).fetchone()
            if not verificar_senha(u['senha_hash'], atual):
                flash('Senha atual incorreta.', 'danger')
            elif nova != conf:
                flash('As senhas não coincidem.', 'danger')
            elif len(nova) < 8:
                flash('A nova senha deve ter pelo menos 8 caracteres.', 'danger')
            else:
                conn.execute('UPDATE usuarios SET senha_hash=? WHERE id=?', (generate_password_hash(nova), u['id']))
                auditar(conn, 'usuario.senha', 'Troca da própria senha')
                flash('Senha alterada.', 'success')
    return render_template('minha_conta.html', cfg=cfg)


@app.route('/api/categorias/<livro>/<tipo>')
@login_required
def api_categorias(livro, tipo):
    return jsonify(CATEGORIAS.get(livro, {}).get(tipo, []))


# ═════════════════════════════════════════════
#  TESOURARIA NACIONAL
# ═════════════════════════════════════════════
@app.route('/nacional')
@papel_required('admin', 'supervisor')
def nacional_inicio():
    """Página inicial da Tesouraria Nacional: o trabalho na ordem lógica."""
    hoje = date.today()
    ano = hoje.year
    ref_ano, ref_mes = (ano, hoje.month - 1) if hoje.month > 1 else (ano - 1, 12)
    with get_db() as conn:
        congs = conn.execute('SELECT * FROM congregacoes WHERE ativo=1 ORDER BY nome').fetchall()
        n_users = conn.execute("SELECT COUNT(*) AS n FROM usuarios WHERE cong_id IS NOT NULL AND ativo=1").fetchone()['n']
        comps = conn.execute('SELECT confirmado_em FROM compromissos c JOIN congregacoes g ON g.id=c.cong_id '
                             'WHERE g.ativo=1 AND c.ano=?', (ano,)).fetchall()
        prox = conn.execute('SELECT COUNT(*) AS n FROM compromissos c JOIN congregacoes g ON g.id=c.cong_id '
                            'WHERE g.ativo=1 AND c.ano=?', (ano + 1,)).fetchone()['n']
        fechs = {f['cong_id']: f['status'] for f in conn.execute(
            'SELECT cong_id, status FROM fechamentos WHERE ano=? AND mes=?', (ref_ano, ref_mes)).fetchall()}
        reg = regras_em(conn)
        n_hist = conn.execute('SELECT COUNT(*) AS n FROM auditoria').fetchone()['n']
    enviados = sum(1 for c in congs if fechs.get(c['id']) in ('enviado', 'recebido'))
    a_conferir = sum(1 for c in congs if fechs.get(c['id']) == 'enviado')
    return render_template('nacional_inicio.html', cfg=get_cfg(), congs=congs, n_users=n_users, ano=ano,
                           n_comp=len(comps), n_conf=sum(1 for c in comps if c['confirmado_em']), prox=prox,
                           ref_nome=f'{MESES[ref_mes - 1]}/{ref_ano}', enviados=enviados, a_conferir=a_conferir,
                           pendentes=len(congs) - enviados, reg=reg, n_hist=n_hist, nacional=config_nacional())


@app.route('/nacional/envios')
@papel_required('admin', 'supervisor')
def nacional_envios():
    hoje = date.today()
    ano = ano_arg(hoje.year)
    with get_db() as conn:
        congs = conn.execute('SELECT * FROM congregacoes WHERE ativo=1 ORDER BY nome').fetchall()
        fechs = conn.execute('SELECT id, cong_id, mes, status, total, comprovante_data FROM fechamentos WHERE ano=?', (ano,)).fetchall()
        comps = {c['cong_id']: c for c in conn.execute('SELECT * FROM compromissos WHERE ano=?', (ano,)).fetchall()}
        reg = regras_em(conn)
    dia = int(reg.get('prazo_dia', 5))
    inicio = (config_nacional().get('inicio_uso') or '2000-01')[:7]
    por = {}
    for f in fechs:
        por.setdefault(f['cong_id'], {})[f['mes']] = f
    linhas, total_ano, total_recebido = [], 0, 0
    for c in congs:
        meses, atrasados = [], 0
        for m in range(1, 13):
            f = por.get(c['id'], {}).get(m)
            venc = R.prazo_envio(ano, m, dia)
            antes_do_sistema = f'{ano}-{m:02d}' < inicio
            atrasado = (not f or f['status'] in ('fechado', 'aprovado')) and hoje > venc and not antes_do_sistema
            if atrasado:
                atrasados += 1
            meses.append({'m': m, 'f': f, 'atrasado': atrasado, 'antes': antes_do_sistema and not f})
            if f and f['status'] in ('enviado', 'recebido'):
                total_ano += f['total']
                if f['status'] == 'recebido':
                    total_recebido += f['total']
        linhas.append({'c': c, 'meses': meses, 'atrasados': atrasados, 'comp': comps.get(c['id'])})
    return render_template('nacional_envios.html', cfg=get_cfg(), ano=ano, anos=ANOS, linhas=linhas,
                           total_ano=total_ano, total_recebido=total_recebido)


@app.route('/nacional/fechamento/<int:fid>/receber', methods=['POST'])
@papel_required('admin')
def nacional_receber(fid):
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=?', (fid,)).fetchone()
        if not f or f['status'] != 'enviado':
            abort(400)
        conn.execute("UPDATE fechamentos SET status='recebido', recebido_por=?, recebido_em=CURRENT_TIMESTAMP WHERE id=?",
                     (session['user_id'], fid))
        auditar(conn, 'nacional.receber', f"{MESES[f['mes'] - 1]}/{f['ano']}", cong_id=f['cong_id'])
        prox = conn.execute("SELECT id FROM fechamentos WHERE status='enviado' ORDER BY ano, mes, id").fetchone()
    flash('Aprovado. Os valores já entraram no Livro da nacional, sem relançar nada.', 'success')
    if request.form.get('seguir') and prox:
        return redirect(url_for('nacional_conferir', fid=prox['id']))
    return redirect(url_for('nacional_envios', ano=f['ano']))


@app.route('/nacional/conferir/<int:fid>')
@papel_required('admin', 'supervisor')
def nacional_conferir(fid):
    """Tela única para a nacional conferir o envio: relatório, comprovante e dízimos do mês, sem relançar nada."""
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=?', (fid,)).fetchone()
        if not f:
            abort(404)
        cong = conn.execute('SELECT * FROM congregacoes WHERE id=?', (f['cong_id'],)).fetchone()
        diz = conn.execute('SELECT * FROM dizimos WHERE cong_id=? AND ano=? AND mes=? ORDER BY id',
                           (f['cong_id'], f['ano'], MESES[f['mes'] - 1])).fetchall()
        envios = conn.execute("""SELECT * FROM transacoes WHERE cong_id=? AND ano=? AND mes=? AND livro='Envios'
                                 AND tipo='Entrada' AND origem IS NULL ORDER BY id""",
                              (f['cong_id'], f['ano'], MESES[f['mes'] - 1])).fetchall()
        pend = conn.execute("""SELECT f.id, f.ano, f.mes, f.total, g.nome FROM fechamentos f JOIN congregacoes g ON g.id=f.cong_id
                               WHERE f.status='enviado' ORDER BY f.ano, f.mes, g.nome""").fetchall()
    proximo = next((p for p in pend if p['id'] != fid), None)
    return render_template('nacional_conferir.html', cfg=get_cfg(), f=f, calc=json.loads(f['calculo']), cong=cong,
                           diz=diz, envios=envios, proximo=proximo, n_pend=len(pend))


@app.route('/nacional/fechamento/<int:fid>/devolver', methods=['POST'])
@papel_required('admin')
def nacional_devolver(fid):
    """Devolve o envio com o motivo: o mês reabre na congregação, que corrige e envia de novo."""
    motivo = request.form.get('motivo', '').strip()
    with get_db() as conn:
        f = conn.execute('SELECT * FROM fechamentos WHERE id=?', (fid,)).fetchone()
        if not f or f['status'] not in ('aprovado', 'enviado'):
            abort(400)
        if len(motivo) < 5:
            flash('Escreva o que a congregação precisa corrigir.', 'danger')
            return redirect(url_for('nacional_conferir', fid=fid))
        cid, ano, mes = f['cong_id'], f['ano'], f['mes']
        conn.execute('DELETE FROM transacoes WHERE cong_id=? AND origem=?', (cid, f'fechamento:{fid}'))
        conn.execute('DELETE FROM fechamentos WHERE id=?', (fid,))
        aviso = json.dumps({'motivo': motivo, 'por': session.get('user_nome'), 'em': datetime.now().strftime('%d/%m/%Y %H:%M')},
                           ensure_ascii=False)
        chave = f'devolvido_{ano}_{mes}'
        if conn.execute('SELECT 1 FROM config WHERE cong_id=? AND key=?', (cid, chave)).fetchone():
            conn.execute('UPDATE config SET value=? WHERE cong_id=? AND key=?', (aviso, cid, chave))
        else:
            conn.execute('INSERT INTO config (cong_id, key, value) VALUES (?,?,?)', (cid, chave, aviso))
        antes = {k: v for k, v in f.items() if k != 'comprovante_arquivo'}
        auditar(conn, 'nacional.devolver', f"{MESES[mes - 1]}/{ano} — motivo: {motivo}", antes=antes, cong_id=cid)
    flash('Envio devolvido. O mês reabriu na congregação com o seu motivo; quando corrigirem, volta para conferir.', 'warning')
    return redirect(url_for('nacional_envios', ano=ano))


def _livro_nacional(conn, ano):
    """Entradas da nacional montadas a partir dos envios das congregações (nada é relançado)."""
    fechs = conn.execute("""SELECT f.id, f.cong_id, f.mes, f.status, f.total, f.calculo, f.comprovante_data, g.nome
                            FROM fechamentos f JOIN congregacoes g ON g.id=f.cong_id
                            WHERE f.ano=? AND f.status IN ('enviado', 'recebido') ORDER BY f.mes, g.nome""", (ano,)).fetchall()
    rotulos, por_linha, por_cong, detalhe = {}, {}, {}, []
    tot_mes = [0.0] * 12
    pend_mes = [0.0] * 12
    for f in fechs:
        calc = json.loads(f['calculo'])
        m = f['mes'] - 1
        if f['status'] != 'recebido':
            pend_mes[m] += f['total']
            continue
        for grupo in ('nacional', 'distrital'):
            for l in calc[grupo]:
                k = (grupo, l['chave'])
                rotulos.setdefault(k, l['rotulo'])
                por_linha.setdefault(k, [0.0] * 12)[m] += l['valor']
                if l['valor']:
                    detalhe.append({'mes': f['mes'], 'cong': f['nome'], 'grupo': grupo, 'rotulo': l['rotulo'],
                                    'valor': l['valor'], 'deposito': f['comprovante_data'], 'fid': f['id']})
        por_cong.setdefault(f['nome'], [0.0] * 12)[m] += f['total']
        tot_mes[m] += f['total']
    linhas = [{'grupo': g, 'rotulo': rotulos[(g, c)], 'meses': v, 'total': sum(v)}
              for (g, c), v in por_linha.items() if sum(v)]
    linhas.sort(key=lambda l: (l['grupo'] != 'nacional', -l['total']))
    congs = [{'nome': n, 'meses': v, 'total': sum(v)} for n, v in sorted(por_cong.items())]
    return {'linhas': linhas, 'congs': congs, 'tot_mes': tot_mes, 'total': sum(tot_mes),
            'pend_mes': pend_mes, 'pendente': sum(pend_mes), 'detalhe': detalhe}


@app.route('/nacional/livro')
@papel_required('admin', 'supervisor')
def nacional_livro():
    ano = ano_arg(date.today().year)
    with get_db() as conn:
        lv = _livro_nacional(conn, ano)
    return render_template('nacional_livro.html', cfg=get_cfg(), ano=ano, anos=ANOS, lv=lv)


@app.route('/nacional/livro.xlsx')
@papel_required('admin', 'supervisor')
def nacional_livro_excel():
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    ano = ano_arg(date.today().year)
    with get_db() as conn:
        lv = _livro_nacional(conn, ano)
    NAVY = PatternFill('solid', fgColor='25307A')
    CLARO = PatternFill('solid', fgColor='E9EEFB')
    BR, B = Font(color='FFFFFF', bold=True), Font(bold=True)
    MOEDA = '"R$" #,##0.00;[Red]"R$" -#,##0.00'
    wb = openpyxl.Workbook()

    def matriz(ws, titulo, cab0, linhas):
        ws.cell(1, 1, 'IGREJA DO NOME DE JESUS — Tesouraria Nacional').font = Font(bold=True, size=13, color='25307A')
        ws.cell(2, 1, f'{titulo} — {ano} (só envios com recebimento confirmado)').font = B
        cols = [cab0] + [m[:3].capitalize() for m in MESES] + ['Total']
        for ci, c in enumerate(cols, 1):
            cell = ws.cell(4, ci, c)
            cell.font, cell.fill = BR, NAVY
            cell.alignment = Alignment(horizontal='center')
            ws.column_dimensions[get_column_letter(ci)].width = 38 if ci == 1 else 13
        r = 5
        for nome, meses in linhas:
            ws.cell(r, 1, nome)
            for i, v in enumerate(meses, 2):
                ws.cell(r, i, round(v, 2) or None).number_format = MOEDA
            ws.cell(r, 14, f'=SUM(B{r}:M{r})').number_format = MOEDA
            r += 1
        ws.cell(r, 1, 'TOTAL').font = B
        for ci in range(2, 15):
            col = get_column_letter(ci)
            c = ws.cell(r, ci, f'=SUM({col}5:{col}{r - 1})' if r > 5 else 0)
            c.number_format, c.font, c.fill = MOEDA, B, CLARO
        ws.cell(r, 1).fill = CLARO
        ws.freeze_panes = 'B5'

    ws = wb.active
    ws.title = 'Por linha do relatório'
    matriz(ws, 'Entradas por linha do Relatório Econômico', 'Linha',
           [(('' if l['grupo'] == 'nacional' else 'Distrital · ') + l['rotulo'], l['meses']) for l in lv['linhas']])
    matriz(wb.create_sheet('Por congregação'), 'Entradas por congregação', 'Congregação',
           [(c['nome'], c['meses']) for c in lv['congs']])
    ws = wb.create_sheet('Detalhe')
    for ci, (c, w) in enumerate(zip(['Mês', 'Congregação', 'Destino', 'Linha', 'Valor', 'Data do depósito'],
                                     [11, 30, 11, 38, 14, 16]), 1):
        cell = ws.cell(1, ci, c)
        cell.font, cell.fill = BR, NAVY
        ws.column_dimensions[get_column_letter(ci)].width = w
    for r, d in enumerate(lv['detalhe'], 2):
        for ci, v in enumerate([MESES[d['mes'] - 1].capitalize(), d['cong'], d['grupo'].capitalize(), d['rotulo'],
                                round(d['valor'], 2), d['deposito'] or ''], 1):
            ws.cell(r, ci, v)
        ws.cell(r, 5).number_format = MOEDA
    ws.auto_filter.ref = f'A1:F{max(2, len(lv["detalhe"]) + 1)}'
    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f'Livro-Nacional-{ano}.xlsx',
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


def base_importada(conn, ano):
    r = conn.execute('SELECT value FROM config_nacional WHERE key=?', (f'base_importada_{ano}',)).fetchone()
    try:
        return json.loads(r['value']) if r else []
    except ValueError:
        return []


def _nome_chaves(nome):
    t = unicodedata.normalize('NFD', nome or '').encode('ascii', 'ignore').decode().lower()
    t = re.sub(r'\b(igreja|congregacao|inj|do|da|de|em|nome|jesus)\b', ' ', t)
    chaves = {re.sub(r'[^a-z0-9]+', ' ', x).strip() for x in [t, re.sub(r'\(.*?\)', '', t)] + re.findall(r'\((.*?)\)', t)}
    return {c for c in chaves if len(c) >= 4}


def _casar_importada(nome, itens):
    """Linha da lista importada que corresponde à congregação (sem acento, sem maiúscula, aceita nome entre parênteses)."""
    mine = _nome_chaves(nome)
    for i in itens:
        outras = _nome_chaves(i['nome'])
        if mine & outras:
            return i
    return None


@app.route('/nacional/cartas', methods=['GET', 'POST'])
@papel_required('admin')
def nacional_cartas():
    ano = ano_arg(date.today().year + (1 if date.today().month >= 11 else 0))
    with get_db() as conn:
        congs = conn.execute('SELECT * FROM congregacoes WHERE ativo=1 ORDER BY nome').fetchall()
        sm = regras_em(conn, f'{ano - 1}-12-31')['salario_minimo']
        reg = regras_em(conn, f'{ano}-01-01')
        janela = R.janela_carta(ano)

        importada = base_importada(conn, ano)
        nomes = {c['id']: c['nome'] for c in congs}

        vinc = {c['id']: c['vinculo_id'] for c in congs if 'vinculo_id' in c.keys() and c['vinculo_id']}

        def proposta(cid):
            if cid in vinc:
                return dict(R.compromisso_auxiliar(nomes.get(vinc[cid], '')), fonte='auxiliar')
            vals = []
            for a, m in janela:
                t = conn.execute('SELECT COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? AND mes=?',
                                 (cid, a, MESES[m - 1])).fetchone()['t']
                vals.append(float(t))
            fonte = 'sistema'
            if not any(vals):
                imp = _casar_importada(nomes.get(cid, ''), importada)
                if imp:
                    n = max(1, min(12, int(imp.get('meses') or 12)))
                    vals = [float(imp['media'])] * n + [0.0] * (12 - n) if imp['media'] else [0.0] * 12
                    fonte = 'planilha'
            p = R.carta_anual(vals, sm, reg, nivelacao_vigente(conn, cid, ano))
            p['fonte'] = fonte
            return p

        if request.method == 'POST' and request.form.get('acao') == 'importar':
            itens, erros = [], []
            for linha in (request.form.get('lista') or '').splitlines():
                partes = [x.strip() for x in re.split(r'[;\t|]', linha) if x.strip()]
                if not partes:
                    continue
                try:
                    media = parse_valor(partes[1]) if len(partes) > 1 and not re.fullmatch(r'(?i)nova', partes[1]) else 0.0
                    meses = int(partes[2]) if len(partes) > 2 else 12
                except (ValueError, IndexError):
                    erros.append(linha)
                    continue
                itens.append({'nome': partes[0][:120], 'media': round(media, 2), 'meses': meses})
            conn.execute('INSERT INTO config_nacional (key, value) VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value',
                         (f'base_importada_{ano}', json.dumps(itens, ensure_ascii=False)))
            casadas = sum(1 for c in congs if _casar_importada(c['nome'], itens))
            auditar(conn, 'carta.importar', f'Base das cartas {ano}: {len(itens)} linhas', depois=itens, cong_id=0)
            flash(f'Lista guardada: {len(itens)} congregações. {casadas} já existem no sistema e aparecem com a média da planilha; '
                  'as outras serão reconhecidas quando a congregação for cadastrada. Confira e use "Emitir as que faltam".'
                  + (f' Linhas não entendidas: {"; ".join(erros)[:200]}' if erros else ''), 'success' if not erros else 'warning')
            return redirect(url_for('nacional_cartas', ano=ano))

        if request.method == 'POST':
            acao = request.form.get('acao')
            alvos = [int(request.form['cong_id'])] if acao in ('emitir', 'manual') else [c['id'] for c in congs]
            for cid in alvos:
                if acao == 'manual' and request.form.get('vinculo') is not None:
                    v = request.form.get('vinculo') or ''
                    vid = int(v) if v.isdigit() and int(v) != cid and int(v) in nomes else None
                    conn.execute('UPDATE congregacoes SET vinculo_id=? WHERE id=?', (vid, cid))
                    if vid:
                        vinc[cid] = vid
                    else:
                        vinc.pop(cid, None)
                if acao == 'manual' and cid in vinc:
                    p = R.compromisso_auxiliar(nomes.get(vinc[cid], ''))
                    obs = 'Pastor auxiliar de ' + nomes.get(vinc[cid], '')
                elif acao == 'manual':
                    cat = request.form.get('categoria')
                    if cat not in R.CATEGORIAS:
                        abort(400)
                    p = {'categoria': cat, 'nivelacao': request.form.get('nivelacao') == '1',
                         'fundo_local_pct': max(0, min(30, int(request.form.get('fundo_local_pct') or 0))),
                         'betel': request.form.get('betel') == '1', 'media': float((request.form.get('media') or '0').replace('.', '').replace(',', '.') if ',' in (request.form.get('media') or '') else (request.form.get('media') or 0)),
                         'meses': int(request.form.get('meses') or 0)}
                    if 'escada_pct1' in reg:
                        try:
                            pn = float((request.form.get('pct_nacional') or '').replace(',', '.'))
                        except ValueError:
                            pn = None
                        if not pn:
                            # % em branco: calcula pela escada com a média digitada (ex.: média da planilha)
                            pn = R.pct_escada(p['media'], sm, reg, nivelacao_vigente(conn, int(request.form['cong_id']), ano),
                                              p['meses'] or 1)['pct_nacional']
                        p['pct_nacional'] = round(max(10.0, min(35.0, pn)), 1)
                        p['nivelacao'] = p['pct_nacional'] > 10
                    obs = request.form.get('observacao', '')[:300] or 'Emitida manualmente'
                else:
                    p = proposta(cid)
                    obs = ('Pastor auxiliar de ' + p.get('principal', '')) if p.get('fonte') == 'auxiliar' else \
                          'Média da planilha (Análise de Rendimento)' if p.get('fonte') == 'planilha' else 'Calculada pelo sistema'
                antes = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
                if acao == 'todas' and antes:
                    continue
                conn.execute('''INSERT INTO compromissos (cong_id, ano, categoria, nivelacao, fundo_local_pct, betel, media, meses, pct_nacional,
                                salario_minimo, observacao, emitido_por, emitido_em, confirmado_por, confirmado_em)
                                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP,NULL,NULL)
                                ON CONFLICT (cong_id, ano) DO UPDATE SET categoria=excluded.categoria, nivelacao=excluded.nivelacao,
                                fundo_local_pct=excluded.fundo_local_pct, betel=excluded.betel, media=excluded.media,
                                meses=excluded.meses, pct_nacional=excluded.pct_nacional, salario_minimo=excluded.salario_minimo, observacao=excluded.observacao,
                                emitido_por=excluded.emitido_por, emitido_em=CURRENT_TIMESTAMP, confirmado_por=NULL, confirmado_em=NULL''',
                             (cid, ano, p['categoria'], int(p['nivelacao']), int(p['fundo_local_pct']), int(p['betel']),
                              p.get('media', 0), p.get('meses', 0), p.get('pct_nacional'), sm, obs, session['user_id']))
                auditar(conn, 'carta.emitir', f'Carta anual {ano}', antes=dict(antes) if antes else None, depois=p, cong_id=cid)
            flash('Cartas emitidas. Os pastores precisam confirmar cada uma no sistema.', 'success')
            return redirect(url_for('nacional_cartas', ano=ano))

        linhas = []
        for c in congs:
            atual = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (c['id'], ano)).fetchone()
            linhas.append({'c': c, 'proposta': proposta(c['id']), 'atual': atual})
        pendentes = [i for i in importada if not any(_casar_importada(c['nome'], [i]) for c in congs)]
    return render_template('nacional_cartas.html', cfg=get_cfg(), ano=ano, anos=ANOS, linhas=linhas, sm=sm,
                           janela=janela, importada=importada, pendentes=pendentes)


def _escada_dados(conn, ano):
    """Escada do ano para todas as congregações ativas (só cálculo; não grava nada)."""
    congs = [c for c in conn.execute('SELECT * FROM congregacoes WHERE ativo=1 ORDER BY nome').fetchall()
             if not ('vinculo_id' in c.keys() and c['vinculo_id'])]   # pastores auxiliares não entram na escada
    sm = regras_em(conn, f'{ano - 1}-12-31')['salario_minimo']
    reg_hoje = regras_em(conn, f'{ano - 1}-12-31')
    reg_novo = dict(reg_hoje, **regras_em(conn, f'{ano}-01-01'))
    janela = R.janela_carta(ano)
    linhas = []
    for c in congs:
        vals = []
        for a, m in janela:
            t = conn.execute('SELECT COALESCE(SUM(dizimo_bruto),0) AS t FROM dizimos WHERE cong_id=? AND ano=? AND mes=?',
                             (c['id'], a, MESES[m - 1])).fetchone()['t']
            vals.append(float(t))
        vig = conn.execute('SELECT nivelacao FROM compromissos WHERE cong_id=? AND ano=?', (c['id'], ano - 1)).fetchone()
        p = R.carta_escada(vals, sm, reg_hoje, reg_novo, bool(vig['nivelacao']) if vig else None)
        linhas.append({'c': c, 'p': p})
    tot = {k: sum((l['p'].get(k) or 0) for l in linhas) for k in
           ('media', 'paga_hoje', 'paga', 'diferenca', 'dd', 'niv', 'betel_valor', 'fundo_local_valor', 'pastor', 'falta_piso')}
    return {'linhas': linhas, 'sm': sm, 'reg': reg_novo, 'janela': janela, 'faixas': R.faixas_escada(reg_novo), 'tot': tot}


# ── Tesouraria Regional: planejamento do ano (sustento pastoral, orçamento) ──
AUTO_REGIONAL = {'dd': 'Dízimo dos Dízimos das congregações', 'niv': 'Nivelação das congregações', 'betel': 'Betel (repasse)',
                 'ajuda': 'Ajudas a pastores (piso de 1 SM)', 'aluguel': 'Aluguéis'}


def _regional_cfg(conn, ano):
    r = conn.execute('SELECT value FROM config_nacional WHERE key=?', (f'regional_{ano}',)).fetchone()
    try:
        d = json.loads(r['value']) if r else {}
    except ValueError:
        d = {}
    d.setdefault('base', 'bruto')
    d.setdefault('saldo_ini', 0)
    d.setdefault('cg', {})
    d.setdefault('lin', [])
    d.setdefault('extras', [])
    return d


def _regional_gravar(conn, ano, d):
    conn.execute('INSERT INTO config_nacional (key, value) VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value',
                 (f'regional_{ano}', json.dumps(d, ensure_ascii=False)))


def _regional_dados(conn, ano):
    """Cada congregação com a entrada média da carta do ano e o que vai para a Regional, o fundo local e o pastor."""
    sm = regras_em(conn, f'{ano - 1}-12-31')['salario_minimo']
    reg = dict(regras_em(conn, f'{ano - 1}-12-31'), **regras_em(conn, f'{ano}-01-01'))
    importada = base_importada(conn, ano)
    congs = [c for c in conn.execute('SELECT * FROM congregacoes WHERE ativo=1 ORDER BY nome').fetchall()
             if not ('vinculo_id' in c.keys() and c['vinculo_id'])]
    rows = []
    for c in congs:
        comp = compromisso_de(conn, c['id'], ano)
        media, pct, fl, fonte = 0.0, 10.0, 1, 'sem entrada'
        if comp and comp.get('media'):
            media, pct, fl, fonte = comp['media'], comp.get('pct_nacional') or 10.0, comp['fundo_local_pct'], 'carta'
        else:
            imp = _casar_importada(c['nome'], importada)
            if imp and imp.get('media'):
                ca = R.carta_anual([float(imp['media'])] * 12, sm, reg)
                media, pct, fl, fonte = float(imp['media']), ca.get('pct_nacional') or 10.0, ca['fundo_local_pct'], 'planilha'
        l = {'dd': 0, 'niv': 0, 'betel': 0, 'fundo_local': 0, 'liquido': 0}
        if media:
            l = R.liquidar_dizimo(media, {'categoria': 'formada', 'pct_nacional': pct, 'fundo_local_pct': fl, 'nivelacao': pct > 10,
                                          'betel': True, 'salario_minimo': sm}, reg)
        rows.append({'chave': f"c{c['id']}", 'nome': c['nome'], 'media': round(media, 2), 'pct': pct, 'fl': fl, 'fonte': fonte,
                     'dd': l['dd'], 'niv': l['niv'], 'betel': l['betel'], 'fundo_local': l['fundo_local'], 'liq': l['liquido'],
                     'nova': not media})
    cfg = _regional_cfg(conn, ano)
    for nome in cfg['extras']:
        rows.append({'chave': 'x:' + nome, 'nome': nome, 'media': 0, 'pct': 10.0, 'fl': 1, 'fonte': 'não cadastrada', 'dd': 0, 'niv': 0,
                     'betel': 0, 'fundo_local': 0, 'liq': 0, 'nova': True})
    return {'sm': sm, 'rows': rows, 'cfg': cfg, 'ano': ano}


@app.route('/nacional/regional')
@papel_required('admin')
def nacional_regional():
    ano = ano_arg(max(2027, date.today().year + (1 if date.today().month >= 11 else 0)))
    with get_db() as conn:
        dados = _regional_dados(conn, ano)
    return render_template('nacional_regional.html', cfg=get_cfg(), ano=ano, anos=ANOS, dados=dados, auto_nomes=AUTO_REGIONAL)


@app.route('/nacional/regional/dados')
@papel_required('admin')
def nacional_regional_json():
    ano = ano_arg(2027)
    with get_db() as conn:
        return jsonify(_regional_cfg(conn, ano))


@app.route('/nacional/regional/salvar', methods=['POST'])
@papel_required('admin')
def nacional_regional_salvar():
    """Grava um campo editado no painel. Corpo JSON: {ano, campo, chave, f, valor}."""
    req = request.get_json(silent=True) or {}
    try:
        ano = int(req.get('ano'))
        campo = req.get('campo')
        valor = req.get('valor')
        with get_db() as conn:
            d = _regional_cfg(conn, ano)
            antes = json.dumps(d, ensure_ascii=False)
            if campo == 'base':
                d['base'] = 'liquido' if valor == 'liquido' else 'bruto'
            elif campo == 'saldo_ini':
                d['saldo_ini'] = round(float(valor), 2)
            elif campo == 'cg':
                f = req.get('f')
                if f not in ('hoje', 'aj', 'al', 'ini'):
                    abort(400)
                v = float(valor)
                v = max(1, min(12, int(round(v)))) if f == 'ini' else round(max(0.0, v), 2)
                d['cg'].setdefault(str(req.get('chave'))[:140], {})[f] = v
            elif campo == 'lin':
                i = int(req.get('chave'))
                if not 0 <= i < len(d['lin']) or d['lin'][i].get('auto'):
                    abort(400)
                d['lin'][i]['v'] = round(float(valor), 2)
            else:
                abort(400)
            _regional_gravar(conn, ano, d)
            auditar(conn, 'regional.editar', f'Tesouraria Regional {ano}: {campo} {req.get("chave") or ""} {req.get("f") or ""} = {valor}',
                    antes=json.loads(antes), depois=d, cong_id=0)
        return jsonify(d)
    except (TypeError, ValueError):
        abort(400)


def _ler_valor(t):
    t = (t or '').strip()
    if not t or t in ('-', '–'):
        return 0.0
    return parse_valor(t)


@app.route('/nacional/regional/importar', methods=['POST'])
@papel_required('admin')
def nacional_regional_importar():
    """Importa as linhas do orçamento e/ou as ajudas e aluguéis por congregação (colar da planilha)."""
    ano = int(request.form.get('ano') or 2027)
    erros = []
    with get_db() as conn:
        d = _regional_cfg(conn, ano)
        antes = json.loads(json.dumps(d))
        orc = (request.form.get('orcamento') or '').strip()
        if orc:
            lin = []
            for linha in orc.splitlines():
                p = [x.strip() for x in re.split(r'[;\t|]', linha)]
                if len(p) < 6 or p[0].upper() not in ('E', 'S'):
                    if linha.strip():
                        erros.append(linha)
                    continue
                try:
                    auto = p[6].lower() if len(p) > 6 and p[6].lower() in AUTO_REGIONAL else ''
                    v = _ler_valor(p[5])
                    lin.append({'t': p[0].lower(), 'n': p[1][:8], 'g': p[2][:80], 'item': p[3][:120], 'fech': _ler_valor(p[4]),
                                'orc': v, 'v': v, 'auto': auto})
                except ValueError:
                    erros.append(linha)
            if lin:
                d['lin'] = lin
        sus = (request.form.get('sustento') or '').strip()
        if sus:
            dados = _regional_dados(conn, ano)
            regs = [r for r in dados['rows'] if not r['chave'].startswith('x:')]
            extras = []
            for linha in sus.splitlines():
                p = [x.strip() for x in re.split(r'[;\t|]', linha)]
                if len(p) < 3 or not p[0]:
                    if linha.strip():
                        erros.append(linha)
                    continue
                try:
                    item = {'hoje': _ler_valor(p[1]), 'al': _ler_valor(p[2])}
                    if len(p) > 3 and p[3]:
                        item['aj'] = _ler_valor(p[3])
                    if len(p) > 4 and p[4]:
                        item['ini'] = max(1, min(12, int(float(p[4]))))
                except ValueError:
                    erros.append(linha)
                    continue
                alvo = next((r for r in regs if _casar_importada(r['nome'], [{'nome': p[0]}])), None)
                chave = alvo['chave'] if alvo else 'x:' + p[0][:120]
                if not alvo:
                    extras.append(p[0][:120])
                d['cg'][chave] = item
            d['extras'] = extras
        if request.form.get('saldo_ini'):
            try:
                d['saldo_ini'] = _ler_valor(request.form.get('saldo_ini'))
            except ValueError:
                erros.append('saldo inicial')
        _regional_gravar(conn, ano, d)
        auditar(conn, 'regional.importar', f'Tesouraria Regional {ano}: importação', antes=antes, depois=d, cong_id=0)
    flash('Dados importados.' + (f' Linhas não entendidas: {"; ".join(erros)[:300]}' if erros else ''),
          'warning' if erros else 'success')
    return redirect(url_for('nacional_regional', ano=ano))


@app.route('/nacional/escada')
@papel_required('admin', 'supervisor')
def nacional_escada():
    ano = ano_arg(max(2027, date.today().year + (1 if date.today().month >= 11 else 0)))
    with get_db() as conn:
        dados = _escada_dados(conn, ano)
    calc = None
    entrada = (request.args.get('entrada') or '').strip()
    if entrada:
        try:
            v = float(entrada.replace('.', '').replace(',', '.')) if ',' in entrada else float(entrada)
            calc = R.escada(v, dados['sm'], dados['reg'])
        except ValueError:
            flash('Digite a entrada só com números, ex.: 8957,64', 'danger')
    return render_template('nacional_escada.html', cfg=get_cfg(), ano=ano, anos=ANOS, calc=calc, entrada=entrada, **dados)


@app.route('/nacional/escada/<int:cid>/<int:ano>')
@papel_required('admin', 'supervisor')
def nacional_escada_carta(cid, ano):
    with get_db() as conn:
        dados = _escada_dados(conn, ano)
    linha = next((l for l in dados['linhas'] if l['c']['id'] == cid), None)
    if not linha:
        abort(404)
    lista = R.lista_compromissos_escada(linha['p'], dados['sm'], dados['reg'])
    return render_template('carta_escada.html', cfg=get_cfg(), ano=ano, anos=ANOS, l=linha, lista=lista,
                           nacional=config_nacional(), hoje=date.today(), **{k: dados[k] for k in ('sm', 'reg', 'janela')})


@app.route('/nacional/carta/<int:cid>/<int:ano>')
@papel_required('admin', 'supervisor')
def nacional_carta_ver(cid, ano):
    with get_db() as conn:
        ctx_c = _carta_ctx(conn, cid, ano)
    if not ctx_c:
        abort(404)
    return render_template('carta.html', cfg=get_cfg(), ano=ano, anos=ANOS, carta=ctx_c, nacional=config_nacional(),
                           visao_nacional=True)


@app.route('/nacional/regras', methods=['GET', 'POST'])
@papel_required('admin')
def nacional_regras():
    with get_db() as conn:
        if request.method == 'POST':
            if request.form.get('acao') == 'conta':
                for k in CONTA_NACIONAL_PADRAO:
                    conn.execute('INSERT INTO config_nacional (key, value) VALUES (?,?) ON CONFLICT (key) DO UPDATE SET value=excluded.value',
                                 (k, request.form.get(k, '')[:200]))
                auditar(conn, 'nacional.conta', 'Dados da conta nacional')
                flash('Dados da conta nacional salvos.', 'success')
            else:
                chave = request.form.get('chave')
                try:
                    valor = float(request.form.get('valor', '').replace(',', '.'))
                    vig = date.fromisoformat(request.form.get('vigencia', '')).isoformat()
                except ValueError:
                    flash('Informe um valor e uma data válidos.', 'danger')
                    return redirect(url_for('nacional_regras'))
                if chave not in R.REGRAS_ROTULOS:
                    abort(400)
                if chave == 'mes_investimento' and (valor != int(valor) or not 1 <= valor <= 12):
                    flash('O mês do fundo de investimento precisa ser um número de 1 a 12.', 'danger')
                    return redirect(url_for('nacional_regras'))
                conn.execute('INSERT INTO regras (chave, valor, vigencia, criado_por) VALUES (?,?,?,?) '
                             'ON CONFLICT (chave, vigencia) DO UPDATE SET valor=excluded.valor, criado_por=excluded.criado_por',
                             (chave, valor, vig, session['user_id']))
                auditar(conn, 'regra.vigencia', f'{chave} = {valor} desde {vig}', cong_id=0)
                flash('Nova vigência registrada. Os meses anteriores continuam com a regra antiga.', 'success')
            return redirect(url_for('nacional_regras'))
        todas = conn.execute('SELECT * FROM regras ORDER BY chave, vigencia DESC').fetchall()
        vigentes = regras_em(conn)
    return render_template('nacional_regras.html', cfg=get_cfg(), regras=todas, vigentes=vigentes,
                           rotulos=R.REGRAS_ROTULOS, nacional=config_nacional(), campos_conta=CONTA_NACIONAL_PADRAO)


@app.route('/nacional/auditoria')
@papel_required('admin')
def nacional_auditoria():
    cid = request.args.get('cong', '')
    with get_db() as conn:
        q = '''SELECT a.*, c.nome AS cong_nome FROM auditoria a LEFT JOIN congregacoes c ON c.id=a.cong_id'''
        p = []
        if cid:
            q += ' WHERE a.cong_id=?'
            p.append(int(cid))
        q += ' ORDER BY a.id DESC LIMIT 500'
        itens = conn.execute(q, p).fetchall()
        congs = conn.execute('SELECT id, nome FROM congregacoes ORDER BY nome').fetchall()
    return render_template('nacional_auditoria.html', cfg=get_cfg(), itens=itens, congs=congs, cong_sel=cid)


# ═════════════════════════════════════════════
#  ADMIN — CONGREGAÇÕES E USUÁRIOS
# ═════════════════════════════════════════════
def _novo_usuario(conn, cid, nome, usuario, senha, papel):
    usuario = usuario.strip().lower()
    if not usuario or not all(ch.isalnum() or ch in '-_.@+' for ch in usuario):
        raise ValueError('Usuário: use o seu e-mail, ou letras minúsculas, números, ponto, - ou _.')
    if len(senha) < 8:
        raise ValueError('A senha precisa ter pelo menos 8 caracteres.')
    dono = conn.execute('SELECT nome, papel FROM usuarios WHERE usuario=?', (usuario,)).fetchone()
    if dono:
        raise ValueError(f'O usuário "{usuario}" já é usado por {dono["nome"]} ({PAPEIS.get(dono["papel"], dono["papel"])}). '
                         'Escolha outro nome de usuário, ou troque o nome do usuário existente em Congregações e usuários (botão do lápis).')
    return conn.insert('INSERT INTO usuarios (cong_id, nome, usuario, senha_hash, papel) VALUES (?,?,?,?,?)',
                       (cid, nome.strip()[:120] or usuario, usuario, generate_password_hash(senha), papel))


@app.route('/admin')
@papel_required('admin')
def admin():
    with get_db() as conn:
        congs = conn.execute('SELECT * FROM congregacoes ORDER BY nome').fetchall()
        users = conn.execute('SELECT id, cong_id, nome, usuario, papel, ativo FROM usuarios ORDER BY papel, nome').fetchall()
    por_cong = {}
    for u in users:
        por_cong.setdefault(u['cong_id'], []).append(u)
    with get_db() as conn:
        codigo = _codigo_pastores(conn)
    link_pastores = url_for('criar_acesso', c=codigo, _external=True)
    return render_template('admin.html', congs=congs, por_cong=por_cong, nacionais=por_cong.get(None, []), cfg=get_cfg(),
                           link_pastores=link_pastores)


@app.route('/admin/nova', methods=['GET', 'POST'])
@papel_required('admin')
def admin_nova_cong():
    if request.method == 'POST':
        nome = request.form['nome'].strip()
        try:
            with get_db() as conn:
                if not nome:
                    raise ValueError('Informe o nome da congregação.')
                legado = 'usuario' in _cols(conn, 'congregacoes')
                if legado:
                    cid = conn.insert('INSERT INTO congregacoes (nome, usuario, senha_hash) VALUES (?,?,?)',
                                      (nome, 'cong-' + secrets.token_hex(6), '-'))
                else:
                    cid = conn.insert('INSERT INTO congregacoes (nome) VALUES (?)', (nome,))
                padrao = _config_defaults(nome)
                padrao['nome_tesoureiro'] = request.form.get('tes_nome', '').strip()[:200]
                padrao['nome_pastor'] = request.form.get('pas_nome', '').strip()[:200]
                for k, v in padrao.items():
                    conn.execute('INSERT INTO config (cong_id, key, value) VALUES (?,?,?) ON CONFLICT (cong_id, key) DO NOTHING',
                                 (cid, k, v))
                unico = request.form.get('usuario_unico') == '1'
                _novo_usuario(conn, cid, request.form.get('tes_nome', ''), request.form['tes_usuario'],
                              request.form['tes_senha'], 'pastor_tesoureiro' if unico else 'tesoureiro')
                if unico:
                    padrao['nome_pastor'] = padrao['nome_tesoureiro']
                    conn.execute("UPDATE config SET value=? WHERE cong_id=? AND key='nome_pastor'", (padrao['nome_tesoureiro'], cid))
                if not unico and request.form.get('pas_usuario'):
                    _novo_usuario(conn, cid, request.form.get('pas_nome', ''), request.form['pas_usuario'],
                                  request.form['pas_senha'], 'pastor')
                auditar(conn, 'admin.nova_congregacao', nome, cong_id=cid)
            flash(f'Congregação "{nome}" criada. Agora faça o cadastro dela (nomes e dízimos do ano anterior).', 'success')
            return redirect(url_for('ver_congregacao', cid=cid))
        except ValueError as e:
            flash(str(e), 'danger')
    return render_template('admin_nova.html', cfg=get_cfg())


@app.route('/admin/usuario/novo', methods=['POST'])
@papel_required('admin')
def admin_novo_usuario():
    papel = request.form.get('papel')
    if papel not in PAPEIS:
        abort(400)
    cid = request.form.get('cong_id') or None
    if papel in ('tesoureiro', 'pastor', 'pastor_tesoureiro') and not cid:
        flash('Tesoureiro e pastor precisam estar ligados a uma congregação.', 'danger')
        return redirect(url_for('admin'))
    if papel in ('admin', 'supervisor'):
        cid = None
    try:
        with get_db() as conn:
            _novo_usuario(conn, int(cid) if cid else None, request.form.get('nome', ''), request.form.get('usuario', ''),
                          request.form.get('senha', ''), papel)
            auditar(conn, 'admin.novo_usuario', f"{request.form.get('usuario')} ({papel})", cong_id=int(cid) if cid else 0)
        flash('Usuário criado.', 'success')
    except ValueError as e:
        flash(str(e), 'danger')
    return redirect(url_for('admin'))


@app.route('/admin/usuario/<int:uid>/senha', methods=['POST'])
@papel_required('admin')
def admin_reset_senha(uid):
    nova = request.form.get('nova_senha', '')
    if len(nova) < 8:
        flash('A senha precisa ter pelo menos 8 caracteres.', 'danger')
        return redirect(url_for('admin'))
    with get_db() as conn:
        conn.execute('UPDATE usuarios SET senha_hash=? WHERE id=?', (generate_password_hash(nova), uid))
        auditar(conn, 'admin.reset_senha', f'Usuário #{uid}', cong_id=0)
    flash('Senha redefinida.', 'success')
    return redirect(url_for('admin'))


@app.route('/admin/usuario/<int:uid>/editar', methods=['POST'])
@papel_required('admin')
def admin_editar_usuario(uid):
    nome = request.form.get('nome', '').strip()[:120]
    usuario = request.form.get('usuario', '').strip().lower()
    if not nome or not usuario or not all(ch.isalnum() or ch in '-_.' for ch in usuario):
        flash('Informe o nome e um usuário com letras minúsculas, números, ponto, - ou _.', 'danger')
        return redirect(url_for('admin'))
    with get_db() as conn:
        u = conn.execute('SELECT * FROM usuarios WHERE id=?', (uid,)).fetchone()
        if not u:
            abort(404)
        outro = conn.execute('SELECT nome FROM usuarios WHERE usuario=? AND id<>?', (usuario, uid)).fetchone()
        if outro:
            flash(f'O usuário "{usuario}" já é usado por {outro["nome"]}.', 'danger')
            return redirect(url_for('admin'))
        conn.execute('UPDATE usuarios SET nome=?, usuario=? WHERE id=?', (nome, usuario, uid))
        auditar(conn, 'admin.editar_usuario', f'Usuário #{uid}', antes={'nome': u['nome'], 'usuario': u['usuario']},
                depois={'nome': nome, 'usuario': usuario}, cong_id=u['cong_id'] or 0)
    if uid == session.get('user_id'):
        session['user_nome'], session['usuario'] = nome, usuario
        flash(f'Seu usuário agora é "{usuario}". Use-o no próximo acesso.', 'success')
    else:
        flash(f'Usuário atualizado: {nome} ({usuario}).', 'success')
    return redirect(url_for('admin'))


@app.route('/admin/usuario/<int:uid>/toggle', methods=['POST'])
@papel_required('admin')
def admin_toggle_usuario(uid):
    if uid == session.get('user_id'):
        flash('Você não pode desativar o próprio acesso.', 'danger')
        return redirect(url_for('admin'))
    with get_db() as conn:
        conn.execute('UPDATE usuarios SET ativo = 1 - ativo WHERE id=?', (uid,))
        auditar(conn, 'admin.toggle_usuario', f'Usuário #{uid}', cong_id=0)
    flash('Acesso atualizado.', 'success')
    return redirect(url_for('admin'))


@app.route('/admin/<int:cid>/toggle', methods=['POST'])
@papel_required('admin')
def admin_toggle_cong(cid):
    with get_db() as conn:
        conn.execute('UPDATE congregacoes SET ativo = 1 - ativo WHERE id=?', (cid,))
        auditar(conn, 'admin.toggle_congregacao', f'Congregação #{cid}', cong_id=cid)
    flash('Status atualizado.', 'success')
    return redirect(url_for('admin'))


def _arquivar(conn, c):
    """Guarda a congregação de teste: muda o nome (libera o nome real), desativa ela e os usuários."""
    marca = ' (teste ' + date.today().strftime('%d/%m/%Y') + ')'
    nome = c['nome'] if '(teste ' in c['nome'] else (c['nome'] + marca)[:160]
    conn.execute('UPDATE congregacoes SET nome=?, ativo=0 WHERE id=?', (nome, c['id']))
    conn.execute("UPDATE config SET value=? WHERE cong_id=? AND key='nome_congregacao'", (nome, c['id']))
    conn.execute("DELETE FROM config WHERE cong_id=? AND key='convite_token'", (c['id'],))
    conn.execute('UPDATE usuarios SET ativo=0 WHERE cong_id=?', (c['id'],))
    auditar(conn, 'admin.arquivar_congregacao', nome, cong_id=c['id'])


@app.route('/admin/congregacao/<int:cid>/arquivar', methods=['POST'])
@papel_required('admin')
def admin_arquivar_cong(cid):
    with get_db() as conn:
        c = conn.execute('SELECT * FROM congregacoes WHERE id=?', (cid,)).fetchone()
        if not c:
            abort(404)
        _arquivar(conn, c)
    flash(f'"{c["nome"]}" foi arquivada. O nome está livre: o pastor pode se cadastrar de novo pelo link.', 'success')
    return redirect(url_for('admin'))


@app.route('/admin/arquivar-todas', methods=['POST'])
@papel_required('admin')
def admin_arquivar_todas():
    if request.form.get('confirmar', '').strip().upper() != 'ARQUIVAR':
        flash('Para arquivar todas, digite ARQUIVAR na caixa de confirmação.', 'warning')
        return redirect(url_for('admin'))
    with get_db() as conn:
        congs = conn.execute('SELECT * FROM congregacoes WHERE ativo=1').fetchall()
        for c in congs:
            _arquivar(conn, c)
    flash(f'{len(congs)} congregações arquivadas. Agora mande o link dos pastores: cada um se cadastra de novo.', 'success')
    return redirect(url_for('admin'))


# ═════════════════════════════════════════════
#  EXPORTAR EXCEL
# ═════════════════════════════════════════════
@app.route('/exportar/excel')
@cong_required
def exportar_excel():
    """Planilha completa do ano (abre no Excel e no Google Planilhas): cadastro, livros, dízimos, resumo e balanço."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    cfg = get_cfg()
    cid = get_cong_id()
    ano = ano_arg(cfg.get('ano_atual', datetime.now().year))
    saldo_ini = float(cfg.get('saldo_ano_anterior', 0) or 0)
    with get_db() as conn:
        trans = conn.execute('SELECT * FROM transacoes WHERE cong_id=? AND ano=?', (cid, ano)).fetchall()
        diz = conn.execute('SELECT * FROM dizimos WHERE cong_id=? AND ano=?', (cid, ano)).fetchall()
        comp = conn.execute('SELECT * FROM compromissos WHERE cong_id=? AND ano=?', (cid, ano)).fetchone()
        cong = conn.execute('SELECT nome FROM congregacoes WHERE id=?', (cid,)).fetchone()

    def ordem(t):
        try:
            d = datetime.strptime(t['data_registro'] or '', '%d/%m/%Y')
        except ValueError:
            d = datetime(ano, R.mes_num(t['mes']), 28)
        return (R.mes_num(t['mes']), d, t['id'])
    trans = sorted(trans, key=ordem)
    diz = sorted(diz, key=lambda d: (R.mes_num(d['mes']), d['id']))

    wb = openpyxl.Workbook()
    NAVY = PatternFill('solid', fgColor='25307A')
    CLARO = PatternFill('solid', fgColor='E9EEFB')
    BR = Font(color='FFFFFF', bold=True)
    B = Font(bold=True)
    MOEDA = '"R$" #,##0.00;[Red]"R$" -#,##0.00'
    fina = Side(style='thin', color='C9D1E3')

    def titulo(ws, texto, ncols):
        ws.cell(1, 1, f'IGREJA DO NOME DE JESUS — {cong["nome"]}').font = Font(bold=True, size=13, color='25307A')
        ws.cell(2, 1, texto).font = Font(bold=True, size=11)
        ws.cell(3, 1, f'Pastor: {cfg.get("nome_pastor") or "—"}   ·   Tesoureiro(a): {cfg.get("nome_tesoureiro") or "—"}').font = Font(color='5D6D7E')
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=ncols)

    def cabec(ws, linha, cols, larguras):
        for ci, (c, w) in enumerate(zip(cols, larguras), 1):
            cell = ws.cell(linha, ci, c)
            cell.font, cell.fill = BR, NAVY
            cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
            ws.column_dimensions[get_column_letter(ci)].width = w
        ws.freeze_panes = ws.cell(linha + 1, 1)

    # 1. Cadastro
    ws = wb.active
    ws.title = 'Cadastro'
    titulo(ws, f'Cadastro e liquidação — {ano}', 2)
    linhas = [('Congregação', cong['nome']), ('Pastor', cfg.get('nome_pastor') or ''), ('Tesoureiro(a)', cfg.get('nome_tesoureiro') or ''),
              ('Auxiliar', cfg.get('nome_auxiliar') or ''), ('Endereço', cfg.get('endereco') or ''), ('Saldo no início do ano', saldo_ini)]
    if comp:
        linhas += [('Classificação', R.CATEGORIAS.get(comp['categoria'], comp['categoria'])),
                   ('Média mensal de dízimos (ano anterior)', comp['media'] or 0),
                   ('Dízimo dos Dízimos', '10%'), ('Nivelação', 'Sim (5%)' if comp['nivelacao'] else 'Não'),
                   ('Betel', 'Sim (4% do líquido)' if comp['betel'] else 'Não'),
                   ('Aporte ao fundo local', f"{comp['fundo_local_pct']}%"),
                   ('Confirmado pelo pastor', 'Sim' if comp['confirmado_em'] else 'Pendente')]
    for i, (k, v) in enumerate(linhas, 5):
        ws.cell(i, 1, k).font = B
        c = ws.cell(i, 2, v)
        if isinstance(v, float):
            c.number_format = MOEDA
    ws.column_dimensions['A'].width = 40
    ws.column_dimensions['B'].width = 45

    # 2. Todos os lançamentos
    ws = wb.create_sheet('Lançamentos')
    titulo(ws, f'Todos os lançamentos — {ano}', 10)
    cols = ['Nº', 'Mês', 'Data', 'Livro', 'Entrada/Saída', 'Tipo', 'Recebido de / pago a', 'Forma', 'Valor', 'Observação']
    cabec(ws, 5, cols, [7, 11, 12, 22, 13, 34, 28, 10, 15, 34])
    for r, t in enumerate(trans, 6):
        vals = [t['id'], t['mes'].capitalize(), t['data_registro'] or '', LIVRO_NOME.get(t['livro'], t['livro']), t['tipo'], t['item'],
                t.get('pessoa') or '', t.get('forma') or '', round(t['valor'], 2),
                (t['obs'] or '') + (' [repasse interno]' if t.get('transferencia') else '')]
        for ci, v in enumerate(vals, 1):
            ws.cell(r, ci, v)
        ws.cell(r, 9).number_format = MOEDA
        ws.cell(r, 5).font = Font(color='1E8449' if t['tipo'] == 'Entrada' else 'A93226', bold=True)
    ws.auto_filter.ref = f'A5:J{max(6, len(trans) + 5)}'

    # 3. Um livro por aba, com saldo corrido por fórmula
    for lv in LIVROS:
        ws = wb.create_sheet(LIVRO_NOME[lv][:31].replace('/', '-'))
        titulo(ws, f'Livro {LIVRO_NOME[lv]} — {ano}', 7)
        cabec(ws, 5, ['Mês', 'Data', 'Tipo', 'Recebido de / pago a', 'Entrada', 'Saída', 'Saldo'], [11, 12, 34, 28, 15, 15, 16])
        ws.cell(6, 3, 'Saldo inicial do ano').font = B
        ws.cell(6, 7, saldo_ini if lv == 'FundoLocal' else 0).number_format = MOEDA
        for c in range(1, 8):
            ws.cell(6, c).fill = CLARO
        r = 7
        for t in (x for x in trans if x['livro'] == lv):
            ws.cell(r, 1, t['mes'].capitalize()); ws.cell(r, 2, t['data_registro'] or '')
            ws.cell(r, 3, t['item']); ws.cell(r, 4, t.get('pessoa') or '')
            ws.cell(r, 5 if t['tipo'] == 'Entrada' else 6, round(t['valor'], 2))
            ws.cell(r, 7, f'=G{r - 1}+E{r}-F{r}')
            for c in (5, 6, 7):
                ws.cell(r, c).number_format = MOEDA
            r += 1
        ws.cell(r, 3, 'TOTAIS DO ANO').font = B
        ws.cell(r, 5, f'=SUM(E7:E{r - 1})' if r > 7 else 0)
        ws.cell(r, 6, f'=SUM(F7:F{r - 1})' if r > 7 else 0)
        ws.cell(r, 7, f'=G{r - 1}')
        for c in range(1, 8):
            ws.cell(r, c).fill = CLARO; ws.cell(r, c).font = B
        for c in (5, 6, 7):
            ws.cell(r, c).number_format = MOEDA

    # 4. Dízimos: liquidação oficial por mês (igual ao fechamento) e os registros
    with get_db() as conn:
        lm = liquidacao_por_mes(conn, cid, ano)
    ws = wb.create_sheet('Dízimos')
    titulo(ws, f'Dízimos e liquidação — {ano}', 7)
    cabec(ws, 5, ['Mês', 'Dízimo bruto', 'Dízimo dos Dízimos', 'Nivelação', 'Betel', 'Fundo local', 'Sustento pastoral'],
          [12, 16, 18, 14, 14, 15, 18])
    r = 6
    for x in lm:
        for ci, v in enumerate([x['mes'].capitalize(), x['bruto'], x['dd'], x['niv'], x['betel'], x['fl'], x['liq']], 1):
            c = ws.cell(r, ci, v)
            if ci >= 2:
                c.number_format = MOEDA
        r += 1
    ws.cell(r, 1, 'TOTAL').font = B
    for ci in range(2, 8):
        col = get_column_letter(ci)
        c = ws.cell(r, ci, f'=SUM({col}6:{col}{r - 1})' if r > 6 else 0)
        c.number_format, c.font = MOEDA, B
    r += 2
    ws.cell(r, 1, 'Registros de dízimo (cada culto ou entrega)').font = B
    r += 1
    for ci, h in enumerate(['Mês', 'Data', 'Dízimo bruto', 'Observação'], 1):
        c = ws.cell(r, ci, h); c.font, c.fill = BR, NAVY
    for d in diz:
        r += 1
        ws.cell(r, 1, d['mes'].capitalize()); ws.cell(r, 2, d['data_registro'] or '')
        ws.cell(r, 3, d['dizimo_bruto']).number_format = MOEDA; ws.cell(r, 4, d['obs'] or '')

    # 5. Resumo mensal
    ws = wb.create_sheet('Resumo mensal')
    titulo(ws, f'Resumo mensal — {ano}', 6)
    cabec(ws, 5, ['Mês', 'Entradas', 'Saídas', 'Resultado', 'Saldo acumulado', 'Dízimos'], [12, 16, 16, 16, 18, 16])
    ws.cell(6, 1, 'Saldo inicial'); ws.cell(6, 5, saldo_ini).number_format = MOEDA
    for i, m in enumerate(MESES):
        r = 7 + i
        reais = [t for t in trans if t['mes'] == m and not t.get('transferencia')]
        e = sum(t['valor'] for t in reais if t['tipo'] == 'Entrada')
        s_ = sum(t['valor'] for t in reais if t['tipo'] == 'Saída')
        ws.cell(r, 1, m.capitalize())
        ws.cell(r, 2, round(e, 2)); ws.cell(r, 3, round(s_, 2))
        ws.cell(r, 4, f'=B{r}-C{r}'); ws.cell(r, 5, f'=E{r - 1}+D{r}')
        ws.cell(r, 6, round(sum(d['dizimo_bruto'] for d in diz if d['mes'] == m), 2))
        for c in range(2, 7):
            ws.cell(r, c).number_format = MOEDA
    ws.cell(19, 1, 'TOTAL').font = B
    for ci in (2, 3, 4, 6):
        col = get_column_letter(ci)
        c = ws.cell(19, ci, f'=SUM({col}7:{col}18)'); c.number_format, c.font = MOEDA, B
    c = ws.cell(19, 5, '=E18'); c.number_format, c.font = MOEDA, B

    # 6. Balanço por livro
    ws = wb.create_sheet('Balanço')
    titulo(ws, f'Balanço por livro — {ano}', 5)
    cabec(ws, 5, ['Livro', 'Saldo inicial', 'Entradas', 'Saídas', 'Saldo final'], [26, 16, 16, 16, 16])
    for i, lv in enumerate(LIVROS):
        r = 6 + i
        e = sum(t['valor'] for t in trans if t['livro'] == lv and t['tipo'] == 'Entrada')
        s_ = sum(t['valor'] for t in trans if t['livro'] == lv and t['tipo'] == 'Saída')
        ws.cell(r, 1, LIVRO_NOME[lv]); ws.cell(r, 2, saldo_ini if lv == 'FundoLocal' else 0)
        ws.cell(r, 3, round(e, 2)); ws.cell(r, 4, round(s_, 2)); ws.cell(r, 5, f'=B{r}+C{r}-D{r}')
        for c in range(2, 6):
            ws.cell(r, c).number_format = MOEDA
    r = 6 + len(LIVROS)
    ws.cell(r, 1, 'TOTAL').font = B
    for ci in range(2, 6):
        col = get_column_letter(ci)
        c = ws.cell(r, ci, f'=SUM({col}6:{col}{r - 1})'); c.number_format, c.font = MOEDA, B
    ws.cell(r + 2, 1, f'Gerado pelo sistema Tesouraria INJ em {datetime.now().strftime("%d/%m/%Y %H:%M")}.').font = Font(italic=True, color='5D6D7E')

    for w in wb.worksheets:
        w.sheet_view.showGridLines = True
        w.page_setup.orientation = 'landscape'
        w.page_setup.fitToWidth = 1
    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    nome = ''.join(ch if ch.isalnum() else '_' for ch in cong['nome']).strip('_')
    return send_file(out, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                     as_attachment=True, download_name=f'Tesouraria_{nome}_{ano}.xlsx')


@app.errorhandler(404)
def nao_encontrada(_):
    """Página ou registro inexistente: volta para o início em vez de mostrar 'Not Found'."""
    if request.path.startswith('/static/'):
        return 'Arquivo não encontrado', 404
    if session.get('user_id'):
        flash('Essa página não existe ou não está disponível. Você voltou para o início.', 'warning')
        return redirect(url_for('inicio'))
    return redirect(url_for('login'))


@app.errorhandler(413)
def muito_grande(_):
    flash('O arquivo é grande demais. O limite é 5 MB.', 'danger')
    return redirect(request.referrer or url_for('inicio'))


@app.cli.command('criar-admin')
def criar_admin_cli():
    """Cria um usuário da Tesouraria Nacional: flask --app app criar-admin"""
    import getpass
    init_db()
    usuario = input('Usuário: ').strip().lower()
    senha = getpass.getpass('Senha (mínimo 8 caracteres): ')
    with get_db() as conn:
        _novo_usuario(conn, None, 'Tesouraria Nacional', usuario, senha, 'admin')
    print('Administrador criado.')


# ═════════════════════════════════════════════
#  MAIN
# ═════════════════════════════════════════════
if os.environ.get('RENDER') and not db.IS_PG:
    raise SystemExit('DATABASE_URL não definida: no Render os dados só ficam guardados num banco Postgres '
                     '(ex.: Neon gratuito). Defina DATABASE_URL antes de publicar.')
init_db()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8080))
    print('\n' + '=' * 60)
    print('  TESOURARIA INJ — Sistema Multi-Congregação')
    print('=' * 60)
    print(f'  Neste computador: http://127.0.0.1:{port}')
    print('  Primeiro acesso: defina ADMIN_SENHA ou rode "flask --app app criar-admin"')
    print('=' * 60 + '\n')
    app.run(debug=False, host='0.0.0.0', port=port)
