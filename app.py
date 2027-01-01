def unificar_pacientes(id_principal, id_duplicado):
    """
    Atualiza todas as referências do paciente duplicado para o paciente principal e remove o duplicado.
    """
    if id_principal == id_duplicado:
        return False, 'IDs iguais, nada a fazer.'

    conn = conectar()
    c = conn.cursor()

    # Atualiza todas as solicitações para apontar para o paciente principal
    c.execute(
        'UPDATE solicitacao SET paciente_id = %s WHERE paciente_id = %s',
        (id_principal, id_duplicado)
    )

    # (Se houver outras tabelas relacionadas, adicionar aqui)

    # Remove o paciente duplicado
    c.execute('DELETE FROM paciente WHERE id = %s', (id_duplicado,))

    conn.commit()
    conn.close()
    return True, 'Unificação concluída com sucesso.'
from flask import Flask, render_template, request, redirect, url_for, jsonify, Response, session, flash
import os
import psycopg
import re
import unicodedata
import json
import urllib.request
from datetime import datetime
import csv
import io
import zipfile
import zlib
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from PIL import Image
from functools import wraps
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv
from db import conectar, criar_tabelas, devolver_conexoes_pendentes
import ia_utils
try:
    import icd10
except ImportError:  # pragma: no cover
    icd10 = None

load_dotenv()

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'trocar-esta-chave-em-producao')
app.teardown_appcontext(devolver_conexoes_pendentes)


@app.errorhandler(Exception)
def tratar_erro_inesperado(erro):
    from werkzeug.exceptions import HTTPException
    if isinstance(erro, HTTPException):
        return erro
    app.logger.exception('Erro 500 em %s %s', request.method, request.path)
    banco_indisponivel = isinstance(erro, psycopg.OperationalError) or type(erro).__name__ == 'PoolTimeout'
    status = 503 if banco_indisponivel else 500
    mensagem = 'Banco de dados temporariamente indisponível. Tente novamente em instantes.' if banco_indisponivel else 'Erro interno do servidor.'
    if request.path.startswith('/api') or request.is_json or 'application/json' in request.headers.get('Accept', ''):
        return jsonify({'erro': mensagem}), status
    return mensagem, status

PUBLIC_ENDPOINTS = {'login', 'logout', 'static'}

def usuario_logado():
    return bool(session.get('usuario_id'))

def apenas_admin():
    return session.get('usuario_perfil') == 'ADMIN'

PERFIL_SETOR = 'SETOR'
ENDPOINTS_SETOR = {
    'index', 'pacientes', 'novo_paciente', 'visualizar_paciente', 'historico_paciente',
    'nova_solicitacao', 'editar_solicitacao', 'editar_dados_solicitacao',
    'solicitacoes', 'pesquisar', 'healthz',
    'api_buscar_paciente', 'api_verificar_paciente_existente',
    'api_verificar_solicitacao_duplicada', 'api_sugestoes_endereco',
    'api_sugestoes_solicitacao', 'api_consultar_cadsus',
    'api_alertas_urgentes', 'api_alertas_antigos', 'cid_sugestoes',
    'adicionar_profissional_solicitante', 'visualizar_solicitacao_pdf',
}

def perfil_setor():
    return session.get('usuario_perfil') == PERFIL_SETOR

def especialidades_permitidas():
    """None = sem restrição; lista = especialidades liberadas ao perfil SETOR."""
    if not perfil_setor():
        return None
    return list(session.get('usuario_especialidades') or [])

def especialidade_permitida(especialidade):
    permitidas = especialidades_permitidas()
    if permitidas is None:
        return True
    if re.match(r'^\d{10}\s+-\s+\S', (especialidade or '').strip()):
        return True
    return (especialidade or '').strip().upper() in permitidas

def serializar_especialidades(lista):
    return '\n'.join(sorted({e.strip().upper() for e in lista if e and e.strip()}))

def desserializar_especialidades(texto):
    return [e.strip().upper() for e in (texto or '').split('\n') if e.strip()]

app.jinja_env.globals['perfil_setor'] = perfil_setor

def login_required_admin(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not usuario_logado():
            return redirect(url_for('login'))
        if not apenas_admin():
            flash('Apenas usuários administradores podem acessar esta área.', 'warning')
            return redirect(url_for('index'))
        return func(*args, **kwargs)
    return wrapper

@app.before_request
def exigir_login_global():
    endpoint = request.endpoint or ''
    if endpoint in PUBLIC_ENDPOINTS or endpoint.startswith('static'):
        return
    if endpoint == 'cid_sugestoes':
        return
    if not usuario_logado():
        return redirect(url_for('login'))
    if perfil_setor() and endpoint not in ENDPOINTS_SETOR:
        flash('Seu perfil não tem acesso a esta área.', 'warning')
        return redirect(url_for('index'))

def garantir_usuario_admin():
    admin_user = os.environ.get('ADMIN_USER', '').strip()
    admin_password = os.environ.get('ADMIN_PASSWORD', '').strip()
    if not admin_user or not admin_password:
        return

    conn = conectar()
    c = conn.cursor()
    c.execute('SELECT id FROM usuario WHERE username = %s', (admin_user,))
    existente = c.fetchone()
    if not existente:
        c.execute(
            'INSERT INTO usuario (nome, username, senha_hash, perfil, ativo) VALUES (%s, %s, %s, %s, %s)',
            ('Administrador', admin_user, generate_password_hash(admin_password), 'ADMIN', True)
        )
        conn.commit()
    conn.close()

def normalizar_data_para_iso(data_str):
    if not data_str:
        return None
    data_str = data_str.strip()
    try:
        if '/' in data_str:
            return datetime.strptime(data_str, '%d/%m/%Y').strftime('%Y-%m-%d')
        return datetime.strptime(data_str, '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        return data_str

def formatar_data_br(data_str):
    if not data_str:
        return ''
    data_str = str(data_str).strip()
    try:
        if '-' in data_str:
            return datetime.strptime(data_str, '%Y-%m-%d').strftime('%d/%m/%Y')
        if '/' in data_str:
            return datetime.strptime(data_str, '%d/%m/%Y').strftime('%d/%m/%Y')
    except ValueError:
        pass
    return data_str

def calcular_idade(data_nascimento):
    if not data_nascimento:
        return ''

    try:
        if isinstance(data_nascimento, str):
            data_nascimento = data_nascimento.strip()
            if '/' in data_nascimento:
                data_nascimento = datetime.strptime(data_nascimento, '%d/%m/%Y').date()
            else:
                data_nascimento = datetime.strptime(data_nascimento, '%Y-%m-%d').date()
        elif isinstance(data_nascimento, datetime):
            data_nascimento = data_nascimento.date()
    except ValueError:
        return ''

    hoje = datetime.now().date()
    idade = hoje.year - data_nascimento.year - ((hoje.month, hoje.day) < (data_nascimento.month, data_nascimento.day))
    return f'{idade} anos'


def normalizar_documento(valor):
    valor = '' if valor is None else str(valor)
    return re.sub(r'\D', '', valor)


def separar_endereco_em_campos(endereco):
    endereco = '' if endereco is None else str(endereco).strip()
    if not endereco:
        return {'rua': '', 'numero': '', 'bairro': '', 'sem_numero': False}

    texto = re.sub(r'\s+', ' ', endereco).strip().upper()
    sem_numero = 'S/N' in texto or 'SEM NUMERO' in texto

    partes = [parte.strip() for parte in re.split(r'\s*,\s*', texto) if parte.strip()]
    if not partes:
        return {'rua': '', 'numero': '', 'bairro': '', 'sem_numero': sem_numero}

    rua = partes[0].strip().rstrip(',').strip()
    numero = ''
    bairro_partes = []

    for parte in partes[1:]:
        parte_limpa = parte.strip()
        if not parte_limpa:
            continue
        if parte_limpa in {'S/N', 'SEM NUMERO'}:
            sem_numero = True
            continue
        if re.match(r'^(?:N[º°]?\s*|NO\.?|S/N)\s*', parte_limpa) or re.fullmatch(r'\d+[A-Z0-9/-]*', parte_limpa):
            numero = re.sub(r'^(?:N[º°]?\s*|NO\.?|S/N)\s*', '', parte_limpa).strip().upper()
            continue
        bairro_partes.append(re.sub(r'^BAIRRO\s+', '', parte_limpa).strip())

    bairro = ', '.join(bairro_partes).strip().rstrip(',').strip()
    if not bairro and len(partes) > 1:
        ultimo = re.sub(r'^BAIRRO\s+', '', partes[-1]).strip()
        if ultimo and ultimo != rua:
            bairro = ultimo

    return {'rua': rua, 'numero': numero, 'bairro': bairro, 'sem_numero': sem_numero}


def montar_endereco(rua='', numero='', bairro='', sem_numero=False):
    partes = []
    rua = (rua or '').strip().upper()
    numero = (numero or '').strip().upper()
    bairro = (bairro or '').strip().upper()
    if rua:
        partes.append(rua)
    if sem_numero:
        partes.append('S/N')
    elif numero:
        partes.append(f'Nº {numero}')
    if bairro:
        partes.append(f'BAIRRO {bairro}')
    return ', '.join(partes)


def _normalizar_nome_campo(nome):
    if nome is None:
        return ''
    return re.sub(r'[^a-z0-9]+', '', str(nome).strip().lower())


def _extrair_valor_do_row(row, aliases):
    if not isinstance(row, dict):
        return None
    for alias in aliases:
        for chave, valor in row.items():
            if _normalizar_nome_campo(chave) == _normalizar_nome_campo(alias):
                return valor
    return None


def _normalizar_item_catalogo(item):
    if not isinstance(item, (list, tuple)) or len(item) < 2:
        return None

    codigo = item[0]
    valor = item[1]

    if isinstance(valor, (list, tuple)):
        if len(valor) >= 2:
            for candidato in reversed(valor):
                if isinstance(candidato, str) and candidato.strip():
                    descricao = candidato
                    break
            else:
                descricao = valor[-1]
        else:
            descricao = valor[0]
    else:
        descricao = valor

    codigo_limpo = str(codigo).strip().upper() if codigo is not None else ''
    descricao_limpa = str(descricao).strip() if descricao is not None else ''
    if not codigo_limpo or not descricao_limpa:
        return None
    return (codigo_limpo, descricao_limpa)


def _ler_catalogo_csv_de_handle(handle, origem):
    amostra = handle.read(4096)
    handle.seek(0)
    delimitador = ';' if ';' in amostra else ',' if ',' in amostra else ','
    reader = csv.DictReader(handle, delimiter=delimitador)
    if reader.fieldnames is None:
        return []

    catalogo = []
    for row in reader:
        codigo = _extrair_valor_do_row(row, ['codigo', 'cid', 'code', 'id', 'subcat', 'cat', 'catinic', 'catfim'])
        descricao = _extrair_valor_do_row(row, ['descricao', 'desc', 'description', 'nome', 'denominacao'])
        if codigo is None or descricao is None:
            continue
        codigo_limpo = str(codigo).strip().upper()
        descricao_limpa = str(descricao).strip()
        if codigo_limpo and descricao_limpa:
            catalogo.append((codigo_limpo, descricao_limpa))
    return catalogo


def carregar_catalogo_cid10():
    caminhos_possiveis = []
    for nome_variavel in ('CID10_CSV_PATH', 'CID10_ZIP_PATH'):
        valor = os.environ.get(nome_variavel, '').strip()
        if valor:
            caminhos_possiveis.append(valor)

    if not caminhos_possiveis:
        for nome_arquivo in ('cid10.zip', 'cid10.csv', 'cid.csv', 'cids.zip', 'cids.csv'):
            caminho = os.path.join(app.root_path, nome_arquivo)
            if os.path.exists(caminho):
                caminhos_possiveis.append(caminho)

    for caminho in caminhos_possiveis:
        if not caminho or not os.path.exists(caminho):
            continue
        try:
            if caminho.lower().endswith('.zip'):
                with zipfile.ZipFile(caminho) as arquivo_zip:
                    arquivos_csv = [nome for nome in arquivo_zip.namelist() if nome.lower().endswith(('.csv', '.txt', '.tsv'))]
                    catalogo_total = []
                    for nome_arquivo in arquivos_csv:
                        with arquivo_zip.open(nome_arquivo) as raw_handle:
                            with io.TextIOWrapper(raw_handle, encoding='utf-8-sig', newline='') as handle:
                                catalogo_total.extend(_ler_catalogo_csv_de_handle(handle, nome_arquivo))
                    if catalogo_total:
                        return catalogo_total
            else:
                with open(caminho, encoding='utf-8-sig', newline='') as handle:
                    catalogo = _ler_catalogo_csv_de_handle(handle, caminho)
                    if catalogo:
                        return catalogo
        except (OSError, UnicodeError, csv.Error, zipfile.BadZipFile):
            continue

    if icd10 is not None and hasattr(icd10, 'codes'):
        try:
            itens = []
            for item in icd10.codes.items():
                normalizado = _normalizar_item_catalogo(item)
                if normalizado is not None:
                    itens.append(normalizado)
            return itens
        except Exception:
            return []

    return []


def traduzir_descricao_cid(texto):
    if not texto:
        return ''

    mapa = {
        'abnormalities of heart beat': 'anormalidades do batimento cardíaco',
        'tachycardia, unspecified': 'taquicardia, não especificada',
        'bradycardia, unspecified': 'bradicardia, não especificada',
        'palpitations': 'palpitações',
        'other abnormalities of heart beat': 'outras anormalidades do batimento cardíaco',
        'unspecified abnormalities of heart beat': 'anormalidades do batimento cardíaco, não especificadas',
        'cardiac murmurs and other cardiac sounds': 'sopros cardíacos e outros sons cardíacos',
        'benign and innocent cardiac murmurs': 'sopros cardíacos benignos e inocentes',
        'cardiac murmur, unspecified': 'sopro cardíaco, não especificado',
        'other cardiac sounds': 'outros sons cardíacos',
        'abnormal blood-pressure reading, without diagnosis': 'leitura anormal da pressão arterial sem diagnóstico',
        'elevated blood-pressure reading, without diagnosis of hypertension': 'pressão arterial elevada sem diagnóstico de hipertensão',
        'cholera': 'cólera',
        'cholera due to vibrio cholerae 01, biovar cholerae': 'cólera devido a vibrio cholerae 01, biovar cólera',
        'cholera due to vibrio cholerae 01, biovar eltor': 'cólera devido a vibrio cholerae 01, biovar eltor',
        'acute rheumatic fever': 'febre reumática aguda',
        'rheumatic fever, unspecified': 'febre reumática, não especificada',
        'hypertension, essential': 'hipertensão essencial',
        'diabetes mellitus, without mention of complication': 'diabetes mellitus sem menção de complicação',
        'acute upper respiratory infections of multiple and unspecified sites': 'infecções agudas das vias respiratórias superiores de múltiplos e sítios não especificados',
        'acute pharyngitis': 'faringite aguda',
        'acute tonsillitis': 'tonsilite aguda',
        'acute laryngitis and tracheitis': 'laringite e traqueíte agudas',
        'sinusitis': 'sinusite',
        'acute bronchitis': 'bronquite aguda',
        'pain, unspecified': 'dor, não especificada',
        'acute pain': 'dor aguda',
        'chronic pain': 'dor crônica',
        'abdominal pain': 'dor abdominal',
        'fever, unspecified': 'febre, não especificada',
        'low back pain': 'dor lombar',
        'medical advice, not otherwise specified': 'orientação médica, não especificada',
        'acute': 'agudo',
        'chronic': 'crônico',
        'unspecified': 'não especificado',
        'without diagnosis': 'sem diagnóstico',
        'without mention of complication': 'sem menção de complicação',
        'acute respiratory infections': 'infecções respiratórias agudas',
        'disease': 'doença',
        'disorder': 'distúrbio',
        'syndrome': 'síndrome',
        'infection': 'infecção',
        'inflammation': 'inflamação',
        'injury': 'lesão',
        'poisoning': 'intoxicação',
        'injury, poisoning and certain other consequences of external causes': 'lesão, intoxicação e outras consequências de causas externas',
        'factors influencing health status and contact with health services': 'fatores que influenciam o estado de saúde e o contato com os serviços de saúde',
        'external causes of morbidity and mortality': 'causas externas de morbidade e mortalidade',
        'other specified': 'outro especificado',
        'other': 'outro',
        'unspecified site': 'sítio não especificado',
        'multiple and unspecified sites': 'múltiplos e sítios não especificados',
        'due to': 'devido a',
        'and': 'e',
        'of': 'de',
        'the': 'o',
        'for': 'para',
        'with': 'com',
        'in': 'em',
        'to': 'para',
        'a': 'um',
        'an': 'um',
        'not': 'não',
        'specified': 'especificado',
        'other specified': 'outro especificado',
        'severe': 'grave',
        'mild': 'leve',
        'generalized': 'generalizado',
        'localized': 'localizado',
        'major': 'maior',
        'minor': 'menor',
        'infectious': 'infeccioso',
        'parasitic': 'parasítico',
        'bacterial': 'bacteriano',
        'viral': 'viral',
        'fungal': 'fúngico',
        'allergic': 'alérgico',
        'asthma': 'asma',
        'bronchitis': 'bronquite',
        'pneumonia': 'pneumonia',
        'conjunctivitis': 'conjuntivite',
        'otitis': 'otite',
        'diarrhoea': 'diarreia',
        'diarrhea': 'diarreia',
        'vomiting': 'vômito',
        'nausea': 'náusea',
        'headache': 'dor de cabeça',
        'cough': 'tosse',
        'fever': 'febre',
        'pain': 'dor',
        'back': 'costas',
        'abdominal': 'abdominal',
        'chest': 'torácico',
        'muscle': 'muscular',
        'stress': 'estresse',
        'sudden': 'repentino',
        'persistent': 'persistente',
        'recurrent': 'recorrente',
        'failure': 'falha',
        'deficiency': 'deficiência',
        'insufficiency': 'insuficiência',
        'hemorrhage': 'hemorragia',
        'ulcer': 'úlcera',
        'cancer': 'câncer',
        'tumor': 'tumor',
    }

    texto_normalizado = texto.strip().lower()
    if texto_normalizado in mapa:
        return mapa[texto_normalizado]

    traduzido = texto
    for chave, valor in mapa.items():
        traduzido = re.sub(rf'\b{re.escape(chave)}\b', valor, traduzido)

    return traduzido if traduzido != texto else texto


def listar_cids_sugestoes(query='', limit=40):
    catalogo = carregar_catalogo_cid10()
    if not catalogo:
        return [
            ('R52.0', 'DOR AGUDA'),
            ('R52.1', 'DOR CRÔNICA'),
            ('R10.0', 'DOR ABDOMINAL'),
            ('R50.9', 'FEBRE, NÃO ESPECIFICADA'),
            ('J00', 'RINITE AGUDA'),
            ('I10', 'HIPERTENSÃO ESSENCIAL'),
            ('E11.9', 'DIABETES MELLITUS SEM COMPLICAÇÃO'),
            ('M54.5', 'DOR LOMBAR'),
            ('Z71.9', 'CONSELHO MÉDICO, NÃO ESPECIFICADO'),
            ('A00', 'COLERA'),
            ('B00', 'HERPES VÍRUS HUMANO 1'),
            ('C50.9', 'NEOPLASIA MALIGNA DA MAMA, NÃO ESPECIFICADA'),
            ('D50.9', 'ANEMIA, NÃO ESPECIFICADA'),
        ]

    termo = (query or '').strip().upper()
    sugestoes = []
    limit = max(1, min(80, int(limit or 40)))

    def normalizar_codigo(codigo):
        if not codigo:
            return ''
        codigo = str(codigo).strip().upper()
        if not codigo:
            return ''
        return codigo

    def preparar_sugestao(codigo, descricao):
        codigo_formatado = normalizar_codigo(codigo)
        descricao_formatada = traduzir_descricao_cid(descricao).upper() if descricao else ''
        texto = f'{codigo_formatado} {descricao_formatada}'
        if termo:
            termo_limpo = termo.strip().upper()
            codigo_sem_ponto = codigo_formatado.replace('.', '')
            termo_sem_ponto = termo_limpo.replace('.', '')
            termo_uma_letra = len(termo_limpo) == 1
            prefixo_codigo = codigo_formatado[:1] if codigo_formatado else ''
            prefixo_codigo_sem_ponto = codigo_sem_ponto[:1] if codigo_sem_ponto else ''
            pode_match = (
                codigo_formatado.startswith(termo_limpo)
                or codigo_sem_ponto.startswith(termo_sem_ponto)
                or termo_limpo in codigo_formatado
                or termo_sem_ponto in codigo_sem_ponto
                or termo_limpo in texto
                or termo_limpo in (descricao_formatada or '')
                or termo_sem_ponto in (descricao_formatada or '').replace(' ', '')
            )
            if termo_uma_letra:
                pode_match = pode_match and (
                    prefixo_codigo == termo_limpo
                    or prefixo_codigo_sem_ponto == termo_sem_ponto
                    or termo_limpo in prefixo_codigo
                    or termo_sem_ponto in prefixo_codigo_sem_ponto
                )
            if not pode_match:
                return None
        if not descricao_formatada:
            return None
        return (codigo_formatado, descricao_formatada)

    def extrair_descricao(item):
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            return ''
        codigo, valor = item
        if isinstance(valor, (list, tuple)):
            if len(valor) > 1:
                return valor[-1]
            return valor[0]
        return valor

    if termo:
        for item in catalogo:
            codigo = item[0]
            descricao = extrair_descricao(item)
            sugestao = preparar_sugestao(codigo, descricao)
            if sugestao is not None:
                sugestoes.append(sugestao)
            if len(sugestoes) >= limit:
                break
        return sugestoes

    prefixos_prioritarios = ['A', 'B', 'C', 'R', 'S']
    prefixos_restantes = ['D', 'E', 'F', 'G', 'H', 'I', 'J', 'K', 'L', 'M', 'N', 'O', 'P', 'Q', 'T', 'U', 'V', 'W', 'X', 'Y', 'Z']
    por_prefixo = {prefixo: [] for prefixo in prefixos_prioritarios + prefixos_restantes}

    for item in catalogo:
        codigo = item[0]
        descricao = extrair_descricao(item)
        sugestao = preparar_sugestao(codigo, descricao)
        if sugestao is None:
            continue
        prefixo = sugestao[0][:1].upper() if sugestao[0] else ''
        if prefixo in por_prefixo:
            por_prefixo[prefixo].append(sugestao)

    if not termo:
        ordem_prefixos = prefixos_prioritarios + prefixos_restantes
        indice = 0
        while len(sugestoes) < limit:
            adicionou = False
            for _ in range(len(ordem_prefixos)):
                prefixo = ordem_prefixos[indice % len(ordem_prefixos)]
                indice += 1
                if not por_prefixo[prefixo]:
                    continue
                sugestoes.append(por_prefixo[prefixo].pop(0))
                adicionou = True
                if len(sugestoes) >= limit:
                    break
            if not adicionou:
                break
        return sugestoes

    while len(sugestoes) < limit:
        adicionou = False
        for prefixo in prefixos_prioritarios + prefixos_restantes:
            if not por_prefixo[prefixo]:
                continue
            sugestoes.append(por_prefixo[prefixo].pop(0))
            adicionou = True
            if len(sugestoes) >= limit:
                break
        if not adicionou:
            break

    return sugestoes


def mapear_dados_cadsus(payload):
    if isinstance(payload, list):
        payload = payload[0] if payload else {}
    if isinstance(payload, dict) and 'dados' in payload and isinstance(payload['dados'], (dict, list)):
        payload = payload['dados']
    if isinstance(payload, list):
        payload = payload[0] if payload else {}
    if not isinstance(payload, dict):
        return {}

    def extrair(*chaves):
        for chave in chaves:
            if chave in payload and payload[chave] not in (None, ''):
                return payload[chave]
        return ''

    nome = str(extrair('nomeCompleto', 'nome', 'nomePaciente', 'nome_completo', 'fullName') or '').strip().upper()
    sus = str(extrair('sus', 'cartaoSus', 'cartao_sus', 'numeroSus', 'susPaciente') or '').strip()
    nome_mae = str(extrair('nomeMae', 'nome_mae', 'mae', 'nomeDaMae', 'motherName') or '').strip().upper()
    nascimento = str(extrair('dataNascimento', 'nascimento', 'birthDate') or '').strip()

    endereco_payload = payload.get('endereco') or payload.get('enderecoPessoa') or payload.get('address') or {}
    endereco = ''
    if isinstance(endereco_payload, dict):
        partes = []
        for chave in ('logradouro', 'rua', 'street', 'logradouroNome'):
            valor = endereco_payload.get(chave)
            if valor:
                partes.append(str(valor).strip().upper())
        numero = endereco_payload.get('numero') or endereco_payload.get('number') or ''
        if numero:
            partes.append(f'Nº {str(numero).strip()}')
        bairro = endereco_payload.get('bairro') or endereco_payload.get('district') or ''
        if bairro:
            partes.append(f'Bairro {str(bairro).strip().upper()}')
        endereco = ', '.join(partes).strip().upper()
    else:
        endereco = str(endereco_payload or '').strip().upper()

    if not endereco:
        endereco = str(extrair('endereco', 'enderecoCompleto', 'address') or '').strip().upper()

    return {
        'nome': nome,
        'sus': sus,
        'nome_mae': nome_mae,
        'nascimento': nascimento,
        'endereco': endereco,
    }


def consultar_cadsus_por_cpf(cpf):
    cpf = normalizar_documento(cpf)
    if not cpf:
        return None

    url_api = os.environ.get('CADSUS_API_URL', '').strip()
    if not url_api:
        return None

    if '{cpf}' in url_api:
        endpoint = url_api.replace('{cpf}', cpf)
    else:
        parsed = urlparse(url_api)
        params = parse_qsl(parsed.query, keep_blank_values=True)
        params.append(('cpf', cpf))
        endpoint = urlunparse(parsed._replace(query=urlencode(params)))

    headers = {'Accept': 'application/json'}
    token = os.environ.get('CADSUS_API_TOKEN', '').strip()
    if token:
        headers['Authorization'] = f'Bearer {token}'

    request = urllib.request.Request(endpoint, headers=headers, method='GET')
    try:
        with urllib.request.urlopen(request, timeout=10) as resposta:
            conteudo = resposta.read().decode('utf-8')
    except Exception:
        return None

    if not conteudo:
        return None

    try:
        payload = json.loads(conteudo)
    except json.JSONDecodeError:
        return None

    return mapear_dados_cadsus(payload)


def normalizar_texto_busca(valor):
    valor = '' if valor is None else str(valor)
    valor = unicodedata.normalize('NFD', valor)
    valor = ''.join(ch for ch in valor if unicodedata.category(ch) != 'Mn')
    valor = re.sub(r'\s+', ' ', valor).strip()
    return valor.upper()

def eh_cpf(valor):
    return len(normalizar_documento(valor)) == 11

def formatar_cpf(valor):
    cpf = normalizar_documento(valor)
    if len(cpf) != 11:
        return '' if valor is None else str(valor).strip()
    return f'{cpf[:3]}.{cpf[3:6]}.{cpf[6:9]}-{cpf[9:]}'

def formatar_identificador_paciente(valor):
    valor = '' if valor is None else str(valor).strip()
    if eh_cpf(valor):
        return formatar_cpf(valor)
    return valor

def formatar_sus(valor):
    sus = normalizar_documento(valor)
    if len(sus) != 15:
        return '' if valor is None else str(valor).strip()
    return f'{sus[:3]} {sus[3:7]} {sus[7:11]} {sus[11:]}'


def listar_tipos_relatorio():
    return ['TODOS', 'CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA']


def tipos_relatorio_ativos():
    return ['CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA']


GRUPOS_EXAMES_RELATORIO = {
    'RESSONANCIA': 'RESSONÂNCIAS',
    'TOMOGRAFIA': 'TOMOGRAFIAS',
    'RADIOGRAFIA': 'RADIOGRAFIAS',
    'ULTRASSONOGRAFIA': 'ULTRASSONOGRAFIAS',
    'MAMOGRAFIA': 'MAMOGRAFIAS',
}


def adicionar_filtro_grupo_exame_relatorio(query, params, grupo_exame):
    if grupo_exame:
        query += (
            " AND translate(UPPER(COALESCE(s.especialidade, '')), "
            "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
            "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
        )
        params.append(f'%{grupo_exame}%')
    return query


def formatar_conclusao_relatorio(conclusao):
    if not conclusao:
        return '-'

    mapa = {
        'PRESENTE': 'Presente',
        'AUSENTE': 'Ausente',
        'CANCELADO': 'Cancelado',
        'RETIRADO': 'Retirado',
        'DUPLICADA': 'Duplicada',
        'OBITO': 'Óbito',
    }
    return mapa.get(str(conclusao).strip().upper(), str(conclusao).strip())


def _normalizar_texto_procedimento(valor):
    if valor is None:
        return ''
    texto = str(valor).strip().upper()
    texto = unicodedata.normalize('NFD', texto)
    texto = ''.join(ch for ch in texto if unicodedata.category(ch) != 'Mn')
    texto = re.sub(r'[^A-Z0-9\s/]+', ' ', texto)
    texto = re.sub(r'\s+', ' ', texto).strip()
    return texto


def _classificar_principio_procedimento(procedimento):
    texto = _normalizar_texto_procedimento(procedimento)
    if not texto:
        return ''
    if 'ULTRASSON' in texto or 'ECOGRAF' in texto:
        return 'ULTRASSONOGRAFIA'
    if 'RESSONAN' in texto:
        return 'RESSONANCIA'
    if 'RADIOGRAF' in texto:
        return 'RADIOGRAFIA'
    if 'TOMOGRAF' in texto:
        return 'TOMOGRAFIA'
    if 'MAMOGRAF' in texto:
        return 'MAMOGRAFIA'
    if 'CONSULT' in texto:
        return 'CONSULTA'
    if 'EXAME' in texto:
        return 'EXAME'
    return texto


def _rotular_principio_procedimento(principio):
    labels = {
        'ULTRASSONOGRAFIA': 'ULTRASSONOGRAFIAS',
        'RESSONANCIA': 'RESSONANCIAS',
        'RADIOGRAFIA': 'RADIOGRAFIAS',
        'TOMOGRAFIA': 'TOMOGRAFIAS',
        'MAMOGRAFIA': 'MAMOGRAFIAS',
        'CONSULTA': 'CONSULTAS',
        'EXAME': 'EXAMES',
    }
    return labels.get(principio, principio)


def agrupar_resumo_por_principio(resumo):
    """Consolida especialidades que pertencem ao mesmo grupo de procedimento."""
    agrupados = {}
    for especialidade, quantidade in resumo or []:
        principio = _classificar_principio_procedimento(especialidade)
        rotulo = _rotular_principio_procedimento(principio) or 'SEM ESPECIALIDADE'
        agrupados[rotulo] = agrupados.get(rotulo, 0) + (quantidade or 0)

    return sorted(agrupados.items(), key=lambda item: (-item[1], item[0]))


def gerar_detalhamento_principio_procedimento(solicitacoes, principio):
    prefixos = {
        'ULTRASSONOGRAFIA': ('ULTRASSONOGRAFIA DE', 'ULTRASSONOGRAFIA', 'ULTRASSOM', 'ECOGRAFIA'),
        'RESSONANCIA': ('RESSONANCIA MAGNETICA DE', 'RESSONANCIA MAGNETICA', 'RESSONANCIA DE', 'RESSONANCIA'),
        'RADIOGRAFIA': ('RADIOGRAFIA DE', 'RADIOGRAFIA', 'RX DE', 'RX'),
        'TOMOGRAFIA': ('TOMOGRAFIA COMPUTADORIZADA DE', 'TOMOGRAFIA DE', 'TOMOGRAFIA'),
        'MAMOGRAFIA': ('MAMOGRAFIA',),
        'CONSULTA': ('CONSULTA EM', 'CONSULTA'),
        'EXAME': ('EXAMES LABORATORIAIS', 'EXAME LABORATORIAL', 'EXAMES', 'EXAME'),
    }
    contagens = {}

    for solicitacao in solicitacoes or []:
        procedimento = solicitacao.get('procedimento') or ''
        if _classificar_principio_procedimento(procedimento) != principio:
            continue

        item = _normalizar_texto_procedimento(procedimento)
        for prefixo in prefixos.get(principio, ()):
            if item.startswith(prefixo):
                item = item[len(prefixo):].strip(' -:/')
                break
        rotulo = item or 'SEM DETALHAMENTO'
        contagens[rotulo] = contagens.get(rotulo, 0) + 1

    total = sum(contagens.values())
    return [
        {
            'label': rotulo,
            'total': quantidade,
            'percentual': round((quantidade / total) * 100, 1) if total else 0,
        }
        for rotulo, quantidade in sorted(contagens.items(), key=lambda item: (-item[1], item[0]))
    ]


def _normalizar_rotulo_procedimento(item):
    if isinstance(item, dict):
        procedimento = item.get('procedimento') or item.get('especialidade') or ''
        tipo = item.get('tipo') or item.get('tipo_procedimento') or ''
    else:
        procedimento = item[1] if len(item) > 1 else ''
        tipo = item[2] if len(item) > 2 else ''

    procedimento_texto = _normalizar_texto_procedimento(procedimento)
    tipo_texto = _normalizar_texto_procedimento(tipo)

    if 'CONSULT' in tipo_texto or 'CONSULT' in procedimento_texto:
        especialidade = procedimento_texto or 'CONSULTA'
        if especialidade in {'CONSULTA', 'CONSULTAS'}:
            return 'CONSULTAS'
        return f'CONSULTA EM {especialidade}'

    if 'EXAME' in tipo_texto or 'EXAME' in procedimento_texto:
        especialidade = procedimento_texto or 'LABORATORIAIS'
        if especialidade in {'LABORATORIO', 'LABORATORIAL', 'LABORATORIAIS'}:
            return 'EXAMES LABORATORIAIS'
        if especialidade.startswith('EXAMES'):
            return especialidade
        return f'EXAMES {especialidade}'

    return _rotular_principio_procedimento(_classificar_principio_procedimento(procedimento))


def gerar_relatorio_procedimentos_sintetico(solicitacoes):
    agrupados = {}
    for item in solicitacoes or []:
        rotulo = _normalizar_rotulo_procedimento(item)
        if not rotulo:
            continue
        if rotulo not in agrupados:
            agrupados[rotulo] = 0
        agrupados[rotulo] += 1

    return [f'{rotulo} ({quantidade})' for rotulo, quantidade in agrupados.items()]


def gerar_relatorio_procedimentos_detalhado(solicitacoes, incluir_pacientes=True):
    linhas = []
    for item in solicitacoes or []:
        if isinstance(item, dict):
            procedimento = item.get('procedimento') or item.get('especialidade') or ''
            paciente_nome = item.get('paciente_nome') or ''
        else:
            procedimento = item[1] if len(item) > 1 else ''
            paciente_nome = item[0] if len(item) > 0 else ''

        procedimento_limpo = str(procedimento).strip()
        if not procedimento_limpo:
            continue
        linha = procedimento_limpo
        if incluir_pacientes and paciente_nome:
            linha = f'{linha} — {paciente_nome}'
        linhas.append(linha)

    return linhas


def resolver_id_paciente(identificador):
    identificador = '' if identificador is None else str(identificador).strip()
    if not identificador:
        return None

    documento = normalizar_documento(identificador)
    conn = conectar()
    c = conn.cursor()

    if documento:
        c.execute(
            '''
            SELECT id
            FROM paciente
            WHERE id = %s
               OR regexp_replace(COALESCE(id, ''), '\\D', '', 'g') = %s
               OR regexp_replace(COALESCE(sus, ''), '\\D', '', 'g') = %s
            ORDER BY CASE WHEN id = %s THEN 0 ELSE 1 END, nome ASC
            LIMIT 1
            ''',
            (identificador, documento, documento, identificador)
        )
    else:
        c.execute('SELECT id FROM paciente WHERE id = %s LIMIT 1', (identificador,))

    paciente = c.fetchone()
    conn.close()
    return paciente[0] if paciente else None

def buscar_paciente_existente_por_documentos(cpf=None, sus=None):
    documentos = []
    for documento in (cpf, sus):
        doc_normalizado = normalizar_documento(documento)
        if doc_normalizado and doc_normalizado not in documentos:
            documentos.append(doc_normalizado)

    if not documentos:
        return None

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT id, nome
        FROM paciente
        WHERE regexp_replace(COALESCE(id, ''), '\\D', '', 'g') = ANY(%s)
           OR regexp_replace(COALESCE(sus, ''), '\\D', '', 'g') = ANY(%s)
        LIMIT 1
        ''',
        (documentos, documentos)
    )
    paciente = c.fetchone()
    conn.close()
    return paciente

def formatar_endereco_lista(endereco):
    import re
    endereco = '' if endereco is None else str(endereco).strip()
    if not endereco:
        return ''

    partes = [parte.strip() for parte in re.split(r'\s*,\s*', endereco) if parte.strip()]
    partes_formatadas = []
    for parte in partes:
        parte_upper = parte.strip().upper()
        if parte_upper in {'S/N', 'SEM NUMERO'}:
            partes_formatadas.append('S/N')
        elif re.match(r'^(?:N[º°]?\s*|NO\.?)', parte_upper):
            numero = re.sub(r'^(?:N[º°]?\s*|NO\.?)', '', parte_upper).strip()
            if numero:
                partes_formatadas.append(numero)
            else:
                partes_formatadas.append('S/N')
        elif parte_upper.startswith('BAIRRO '):
            partes_formatadas.append(parte_upper[len('BAIRRO '):].strip())
        else:
            partes_formatadas.append(parte_upper)

    endereco_formatado = ', '.join(partes_formatadas).strip().strip(',').strip()

    sufixo = 'FERNANDO PEDROZA, RN.'
    endereco_normalizado = endereco_formatado.upper().replace('.', '')
    if 'FERNANDO PEDROZA' in endereco_normalizado and 'RN' in endereco_normalizado:
        return endereco_formatado

    separador = ', ' if not endereco_formatado.endswith(',') else ' '
    return f'{endereco_formatado}{separador}{sufixo}'

def escapar_texto_pdf(texto):
    texto = '' if texto is None else str(texto)
    texto = texto.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')
    return texto.encode('latin-1', errors='replace').decode('latin-1')

def quebrar_linha_pdf(texto, limite=58):
    texto = '' if texto is None else str(texto).strip()
    if not texto:
        return ['']

    palavras = texto.split()
    linhas = []
    atual = ''

    for palavra in palavras:
        candidato = f'{atual} {palavra}'.strip()
        if len(candidato) <= limite:
            atual = candidato
        else:
            if atual:
                linhas.append(atual)
            while len(palavra) > limite:
                linhas.append(palavra[:limite])
                palavra = palavra[limite:]
            atual = palavra

    if atual:
        linhas.append(atual)

    return linhas or ['']

def comando_texto_pdf(x, y, texto, fonte='F1', tamanho=11, cor=(0, 0, 0)):
    r, g, b = cor
    return (
        'q\n'
        f'{r:.3f} {g:.3f} {b:.3f} rg\n'
        f'BT /{fonte} {tamanho} Tf 1 0 0 1 {x} {y} Tm ({escapar_texto_pdf(texto)}) Tj ET\n'
        'Q'
    )

def comando_texto_centralizado_pdf(centro_x, y, texto, largura_maxima, fonte='F1', tamanho=11, cor=(0, 0, 0)):
    texto = '' if texto is None else str(texto)
    largura_estimada = min(len(texto) * tamanho * 0.5, largura_maxima)
    x = centro_x - (largura_estimada / 2)
    return comando_texto_pdf(round(x, 2), y, texto, fonte=fonte, tamanho=tamanho, cor=cor)

def comando_linha_pdf(x1, y1, x2, y2, cor=(0, 0, 0), espessura=1):
    r, g, b = cor
    return (
        'q\n'
        f'{r:.3f} {g:.3f} {b:.3f} RG\n'
        f'{espessura} w\n'
        f'{x1} {y1} m\n'
        f'{x2} {y2} l\n'
        'S\n'
        'Q'
    )

def comando_retangulo_pdf(x, y, largura, altura, cor_borda=None, cor_fundo=None, espessura=1):
    comandos = ['q']

    if cor_fundo:
        r, g, b = cor_fundo
        comandos.append(f'{r:.3f} {g:.3f} {b:.3f} rg')

    if cor_borda:
        r, g, b = cor_borda
        comandos.append(f'{r:.3f} {g:.3f} {b:.3f} RG')
        comandos.append(f'{espessura} w')

    operador = 'S'
    if cor_fundo and cor_borda:
        operador = 'B'
    elif cor_fundo:
        operador = 'f'

    comandos.append(f'{x} {y} {largura} {altura} re {operador}')
    comandos.append('Q')
    return '\n'.join(comandos)


def comando_imagem_pdf(x, y, largura, altura):
    return (
        'q\n'
        f'{largura} 0 0 {altura} {x} {y} cm\n'
        '/Im1 Do\n'
        'Q'
    )

def formatar_periodo_relatorio(data_inicio, data_fim):
    if data_inicio and data_fim:
        return f'{data_inicio} a {data_fim}'
    if data_inicio:
        return f'A partir de {data_inicio}'
    if data_fim:
        return f'Ate {data_fim}'
    return 'Todos os periodos'

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib.enums import TA_LEFT
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image as ReportLabImage
from reportlab.graphics.shapes import Drawing, Rect, String
from xml.sax.saxutils import escape


def _grafico_barras_pdf(titulo, dados, largura=460, altura_por_item=22):
    """Cria um gráfico de barras horizontal vetorial para uso em relatórios PDF."""
    if not dados:
        return None

    altura = max(44, len(dados) * altura_por_item + 8)
    desenho = Drawing(largura, altura)
    largura_barra = 270
    x_barra = 145
    cor = colors.HexColor('#0d6efd')

    for indice, item in enumerate(dados):
        y = altura - (indice + 1) * altura_por_item + 5
        percentual = max(0, min(100, float(item.get('percentual', 0) or 0)))
        desenho.add(String(0, y + 4, str(item.get('label', '')), fontName='Helvetica', fontSize=8))
        desenho.add(Rect(x_barra, y, largura_barra, 11, fillColor=colors.HexColor('#e9ecef'), strokeColor=None))
        desenho.add(Rect(x_barra, y, largura_barra * percentual / 100, 11, fillColor=cor, strokeColor=None))
        desenho.add(String(x_barra + largura_barra + 8, y + 3, f"{item.get('total', 0)} ({percentual:g}%)", fontName='Helvetica-Bold', fontSize=8))

    return desenho


def gerar_pdf_relatorio_resumo(resumo, tipo, especialidade, data_inicio, data_fim, total_registros, pacientes_por_especialidade=None, graficos_relatorio=None, incluir_nomes_resumo=True):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=0.6 * inch, leftMargin=0.6 * inch, topMargin=0.7 * inch, bottomMargin=0.7 * inch)
    styles = getSampleStyleSheet()
    style_title = styles['Title']
    style_title.fontName = 'Helvetica-Bold'
    style_title.fontSize = 14
    style_title.leading = 16
    style_normal = styles['BodyText']
    style_normal.fontName = 'Helvetica'
    style_normal.fontSize = 9
    style_small = styles['BodyText']
    style_small.fontName = 'Helvetica'
    style_small.fontSize = 8
    style_heading = styles['Heading2']
    style_heading.fontName = 'Helvetica-Bold'
    style_heading.fontSize = 11

    data_geracao = datetime.now().strftime('%d/%m/%Y %H:%M')
    periodo = formatar_periodo_relatorio(data_inicio, data_fim)

    story = []
    story.append(Paragraph('Secretaria Municipal de Saúde de Fernando Pedroza', styles['Heading1']))
    story.append(Paragraph('Relatório de Especialidades Realizadas', style_title))
    story.append(Paragraph('Procedimentos concluídos agrupados por especialidade', style_normal))
    story.append(Spacer(1, 0.1 * inch))
    story.append(Paragraph(f'Gerado em: {data_geracao}', style_normal))
    story.append(Paragraph(f'Tipo: {tipo.title() if tipo else "Todos"}', style_normal))
    story.append(Paragraph(f'Especialidade: {especialidade if especialidade else "Todas"}', style_normal))
    story.append(Paragraph(f'Período: {periodo}', style_normal))
    story.append(Paragraph(f'Total realizado: {total_registros}', style_normal))
    story.append(Spacer(1, 0.15 * inch))
    story.append(Paragraph('Resumo por especialidade', style_heading))
    story.append(Spacer(1, 0.05 * inch))

    if resumo:
        rows = [['Especialidade', 'Quantidade']]
        for especialidade_item, quantidade in resumo:
            descricao = especialidade_item if especialidade_item else 'Sem especialidade informada'
            rows.append([descricao, str(quantidade)])

        table = Table(rows, repeatRows=1, colWidths=[5.4 * inch, 0.9 * inch])
        table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0d6efd')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, 0), 9),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#d0d7de')),
            ('ALIGN', (1, 1), (1, -1), 'CENTER'),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
            ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 1), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(table)
    else:
        story.append(Paragraph('Nenhum registro encontrado para os filtros informados.', style_normal))

    graficos_relatorio = graficos_relatorio or {}
    graficos = [
        ('Procedimentos por tipo', graficos_relatorio.get('tipos', [])),
        ('Atendimentos por financiamento', graficos_relatorio.get('financiamentos', [])),
        ('Principais especialidades', graficos_relatorio.get('especialidades', [])),
        ('Atendimentos por sexo', graficos_relatorio.get('sexos', [])),
    ]
    if graficos_relatorio.get('itens_especialidade'):
        graficos.append((
            f"Itens em {graficos_relatorio.get('titulo_detalhamento_especialidade')}",
            graficos_relatorio['itens_especialidade'],
        ))
    graficos_disponiveis = [(titulo_grafico, dados) for titulo_grafico, dados in graficos if dados]
    if graficos_disponiveis:
        story.append(Spacer(1, 0.18 * inch))
        story.append(Paragraph('Gráficos do relatório', style_heading))
        for titulo_grafico, dados in graficos_disponiveis:
            story.append(Spacer(1, 0.08 * inch))
            story.append(Paragraph(titulo_grafico, style_normal))
            grafico = _grafico_barras_pdf(titulo_grafico, dados)
            if grafico is not None:
                story.append(grafico)

    doc.build(story)
    return buffer.getvalue()


def gerar_pdf_relatorio_texto(conteudo, titulo, periodo, tipo='Sintético'):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter, rightMargin=0.7 * inch, leftMargin=0.7 * inch, topMargin=0.7 * inch, bottomMargin=0.7 * inch)

    font_name = 'Helvetica-UTF8'
    registered_fonts = set(pdfmetrics.getRegisteredFontNames())
    if font_name not in registered_fonts:
        caminhos_fontes = []
        base_path = os.path.join(app.root_path, 'static', 'fonts', 'arial.ttf')
        if os.path.exists(base_path):
            caminhos_fontes.append(base_path)
        system_root = os.environ.get('SystemRoot') or os.environ.get('WINDIR') or r'C:\Windows'
        caminhos_fontes.extend([
            os.path.join(system_root, 'Fonts', 'arial.ttf'),
            os.path.join(system_root, 'Fonts', 'Arial.ttf'),
            os.path.join(system_root, 'Fonts', 'arialbd.ttf'),
            os.path.join(system_root, 'Fonts', 'verdana.ttf'),
        ])
        for caminho_fonte in caminhos_fontes:
            try:
                if os.path.exists(caminho_fonte):
                    pdfmetrics.registerFont(TTFont(font_name, caminho_fonte))
                    break
            except Exception:
                continue

    styles = getSampleStyleSheet()

    style_heading = styles['Heading1']
    style_heading.fontName = font_name if font_name in set(pdfmetrics.getRegisteredFontNames()) else 'Helvetica-Bold'
    style_heading.fontSize = 13
    style_heading.leading = 16
    style_heading.textColor = colors.white

    style_title = styles['Heading2']
    style_title.fontName = font_name if font_name in set(pdfmetrics.getRegisteredFontNames()) else 'Helvetica-Bold'
    style_title.fontSize = 12
    style_title.leading = 14
    style_title.textColor = colors.white

    style_normal = styles['BodyText']
    style_normal.fontName = font_name if font_name in set(pdfmetrics.getRegisteredFontNames()) else 'Helvetica'
    style_normal.fontSize = 9
    style_normal.leading = 11

    style_meta = styles['BodyText']
    style_meta.fontName = font_name if font_name in set(pdfmetrics.getRegisteredFontNames()) else 'Helvetica'
    style_meta.fontSize = 8
    style_meta.leading = 10

    data_geracao = datetime.now().strftime('%d/%m/%Y %H:%M')
    story = []

    imagem_logo = None
    caminho_logo = os.path.join(app.root_path, 'static', 'image_7426c3df.png')
    if os.path.exists(caminho_logo):
        try:
            imagem_logo = ReportLabImage(caminho_logo, width=0.44 * inch, height=0.44 * inch)
        except Exception:
            imagem_logo = None

    if imagem_logo is not None:
        header_cells = [
            [
                ReportLabImage(caminho_logo, width=0.44 * inch, height=0.44 * inch),
                Paragraph('<font color="white"><b>SIGA SAÚDE</b><br/>Secretaria Municipal de Saúde de Fernando Pedroza</font>', style_heading),
            ]
        ]
        header_block = Table(header_cells, colWidths=[0.6 * inch, 5.8 * inch], repeatRows=1)
        header_block.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0d6efd')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (0, 0), (0, 0), 'CENTER'),
            ('ALIGN', (1, 0), (1, 0), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 10),
            ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ]))
    else:
        header_content = Paragraph(
            '<font color="white"><b>SIGA SAÚDE</b><br/>Secretaria Municipal de Saúde de Fernando Pedroza</font>',
            style_heading,
        )
        header_block = Table(
            [[header_content]],
            colWidths=[6.4 * inch],
            repeatRows=1,
        )
        header_block.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0d6efd')),
            ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
            ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
            ('LEFTPADDING', (0, 0), (-1, -1), 10),
            ('RIGHTPADDING', (0, 0), (-1, -1), 10),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ]))

    story.append(header_block)

    story.append(Spacer(1, 0.08 * inch))
    story.append(Paragraph(titulo or 'Relatório', style_title))
    story.append(Spacer(1, 0.12 * inch))

    linhas = []
    for linha in (conteudo or '').splitlines():
        linha_limpa = linha.strip()
        if linha_limpa:
            linhas.append(linha_limpa)

    linhas_tabela = []
    for linha in linhas:
        if '|' in linha:
            linhas_tabela.append(linha)
        elif '(' in linha and ')' in linha and linha.rfind('(') < len(linha) - 1:
            nome, quantidade = linha.rsplit('(', 1)
            quantidade = quantidade[:-1].strip()
            if nome.strip() and quantidade.isdigit():
                linhas_tabela.append(f"{nome.strip()}|{quantidade}")

    if linhas_tabela:
        rows = [['Especialidade', 'Quantidade']]
        for linha in linhas_tabela:
            if '|' not in linha:
                continue
            especialidade, quantidade = [parte.strip() for parte in linha.split('|', 1)]
            rows.append([especialidade, quantidade])
        if len(rows) > 1:
            table = Table(rows, repeatRows=1, colWidths=[3.2 * inch, 0.9 * inch])
            table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0d6efd')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
                ('FONTNAME', (0, 0), (-1, 0), font_name if font_name in set(pdfmetrics.getRegisteredFontNames()) else 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 8),
                ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#d0d7de')),
                ('ALIGN', (1, 1), (1, -1), 'CENTER'),
                ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
                ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
                ('FONTNAME', (0, 1), (-1, -1), font_name if font_name in set(pdfmetrics.getRegisteredFontNames()) else 'Helvetica'),
                ('FONTSIZE', (0, 1), (-1, -1), 8),
                ('TOPPADDING', (0, 0), (-1, -1), 4),
                ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ]))
            story.append(table)
            story.append(Spacer(1, 0.08 * inch))
            story.append(Paragraph(f'Tipo: {tipo}', style_meta))
            story.append(Paragraph(f'Período: {periodo or "Todos os registros"}', style_meta))
            doc.build(story)
            return buffer.getvalue()

    texto_formatado = '<br/>'.join(linhas) if linhas else 'Nenhum conteúdo disponível.'
    story.append(Paragraph(texto_formatado, style_normal))

    doc.build(story)
    return buffer.getvalue()


def _carregar_imagem_pdf(caminho_imagem, largura=None, altura=None):
    if not caminho_imagem or not os.path.exists(caminho_imagem):
        return None

    try:
        with Image.open(caminho_imagem) as img:
            img = img.convert('RGB')
            if largura is not None and altura is not None:
                img = img.resize((int(largura), int(altura)))
            elif largura is not None:
                largura_original = img.width
                altura_original = img.height
                if largura_original > 0:
                    proporcao = altura_original / largura_original
                    img = img.resize((int(largura), int(largura * proporcao)))
            elif altura is not None:
                largura_original = img.width
                altura_original = img.height
                if altura_original > 0:
                    proporcao = largura_original / altura_original
                    img = img.resize((int(altura * proporcao), int(altura)))

            dados = img.tobytes()
            dados_comprimidos = zlib.compress(dados)
            return dados_comprimidos, img.width, img.height
    except Exception:
        return None


def gerar_pdf_relatorio_paciente(paciente_relatorio, relatorio_paciente):
    largura_pagina = 842
    altura_pagina = 595
    margem_x = 42
    margem_y = 36
    largura_util = largura_pagina - margem_x * 2
    rodape_y = margem_y
    y_atual = altura_pagina - 110
    data_geracao = datetime.now().strftime('%d/%m/%Y %H:%M')

    paciente_nascimento = None
    paciente_cpf = ''
    paciente_sus = ''
    idade_paciente = ''
    if paciente_relatorio:
        paciente_nascimento = paciente_relatorio[2] if len(paciente_relatorio) > 2 else None
        paciente_sus = paciente_relatorio[3] if len(paciente_relatorio) > 3 else ''
        idade_paciente = calcular_idade(paciente_nascimento)
        if paciente_relatorio[0] and eh_cpf(paciente_relatorio[0]):
            paciente_cpf = formatar_identificador_paciente(paciente_relatorio[0])

    cor_primaria = (0.121, 0.466, 0.705)
    cor_primaria_escura = (0.082, 0.247, 0.396)
    cor_texto = (0.149, 0.164, 0.196)
    cor_muted = (0.420, 0.451, 0.482)
    cor_borda = (0.820, 0.843, 0.878)
    cor_fundo_box = (0.953, 0.965, 0.980)
    cor_linha_alternada = (0.976, 0.980, 0.988)
    cor_branca = (1, 1, 1)
    imagem_logo = None
    try:
        imagem_logo = _carregar_imagem_pdf(os.path.join(app.root_path, 'static', 'image_7426c3df.png'), largura=40, altura=40)
    except Exception:
        imagem_logo = None

    def adicionar(comando):
        paginas[-1].append(comando)

    def texto(x, y, conteudo, fonte='F1', tamanho=9, cor=cor_texto):
        adicionar(comando_texto_pdf(x, y, str(conteudo) if conteudo is not None else '', fonte=fonte, tamanho=tamanho, cor=cor))

    def nova_pagina(primeira=False):
        nonlocal y_atual
        paginas.append([])
        topo_titulo = altura_pagina - 48
        adicionar(comando_retangulo_pdf(margem_x, topo_titulo - 56, largura_util, 56, cor_fundo=cor_primaria, cor_borda=cor_primaria))
        if imagem_logo:
            adicionar(comando_imagem_pdf(margem_x + 18, topo_titulo - 48, 40, 40))
        adicionar(comando_texto_centralizado_pdf(margem_x + largura_util / 2 + 28, topo_titulo - 20, 'Secretaria Municipal de Saude de Fernando Pedroza', largura_util - 100, fonte='F2', tamanho=11, cor=(0.910, 0.949, 0.984)))
        adicionar(comando_texto_centralizado_pdf(margem_x + largura_util / 2 + 28, topo_titulo - 38, 'Relatorio do Paciente', largura_util - 100, fonte='F2', tamanho=16, cor=(0.910, 0.949, 0.984)))
        if primeira:
            altura_cabecalho = 60
            adicionar(comando_retangulo_pdf(margem_x, topo_titulo - 150, largura_util, altura_cabecalho, cor_fundo=cor_fundo_box, cor_borda=cor_borda))
            texto(margem_x + 12, topo_titulo - 82, f'Gerado em: {data_geracao}', tamanho=9, cor=cor_muted)
            if paciente_relatorio:
                col_width = (largura_util - 24) / 2
                nome_texto = f'Nome: {paciente_relatorio[1]}' if paciente_relatorio[1] else 'Nome: -'
                cpf_texto = f'CPF: {paciente_cpf if paciente_cpf else "-"}'
                nascimento_texto = f'Nascimento: {formatar_data_br(paciente_nascimento) if paciente_nascimento else "-"}'
                idade_texto = f'Idade: {idade_paciente if idade_paciente else "-"}'
                texto(margem_x + 12, topo_titulo - 100, nome_texto, tamanho=9, cor=cor_texto)
                texto(margem_x + 12, topo_titulo - 114, cpf_texto, tamanho=9, cor=cor_texto)
                texto(margem_x + 12 + col_width, topo_titulo - 100, nascimento_texto, tamanho=9, cor=cor_texto)
                texto(margem_x + 12 + col_width, topo_titulo - 114, idade_texto, tamanho=9, cor=cor_texto)
            else:
                texto(margem_x + 12, topo_titulo - 86, 'Paciente nao encontrado', tamanho=10, cor=cor_texto)
            y_header = altura_pagina - 238
            y_atual = altura_pagina - 258
        else:
            y_header = altura_pagina - 132
            y_atual = altura_pagina - 152
        adicionar(comando_retangulo_pdf(margem_x, y_header - 14, largura_util, 24, cor_fundo=cor_primaria_escura, cor_borda=cor_primaria_escura))
        x = margem_x + 8
        col_widths = [40, 60, 50, 50, 50, 140, 50, 50, 120, 80, 90]
        headers = ['ID', 'Solicitacao', 'Entrada', 'Tipo', 'Idade', 'Especialidade', 'Status', 'Realizacao', 'Unidade', 'Financiamento', 'Conclusão']
        for idx, header in enumerate(headers):
            largura_celula = col_widths[idx]
            texto(x + 2, y_header - 2, header, fonte='F2', tamanho=8, cor=cor_branca)
            x += largura_celula

    def adicionar_linha_solicitacao(solicitacao, indice):
        nonlocal y_atual
        financiamento_exibicao = solicitacao[10] or ''
        if financiamento_exibicao.upper() == 'CONVENIO':
            financiamento_exibicao = 'RECURSOS PROPRIOS'

        valores = [
            str(solicitacao[0]),
            formatar_data_br(solicitacao[1]) if solicitacao[1] else '',
            formatar_data_br(solicitacao[2]) if solicitacao[2] else '',
            solicitacao[3] or '',
            idade_paciente,
            solicitacao[4] or '',
            solicitacao[6] or '',
            formatar_data_br(solicitacao[7]) if solicitacao[7] else '',
            solicitacao[8] or '',
            financiamento_exibicao,
            formatar_conclusao_relatorio(solicitacao[9] if len(solicitacao) > 9 else '')
        ]
        col_widths = [40, 60, 50, 50, 50, 140, 50, 50, 120, 80, 90]
        limites = [8, 12, 10, 10, 8, 24, 10, 10, 18, 12, 12]
        linhas_por_coluna = []

        for idx, valor in enumerate(valores):
            limite = limites[idx] if idx < len(limites) else 15
            linhas_por_coluna.append(quebrar_linha_pdf(valor, limite=limite))

        altura_linha = 14 * max(len(linhas) for linhas in linhas_por_coluna)
        if altura_linha < 18:
            altura_linha = 18

        if y_atual - altura_linha < rodape_y + 40:
            nova_pagina()

        cor_fundo = cor_linha_alternada if indice % 2 == 0 else cor_branca
        adicionar(comando_retangulo_pdf(margem_x, y_atual - altura_linha, largura_util, altura_linha, cor_fundo=cor_fundo, cor_borda=cor_borda))

        x = margem_x + 8
        for idx, linhas in enumerate(linhas_por_coluna):
            largura_celula = col_widths[idx]
            for linha_idx, linha_texto in enumerate(linhas):
                texto(x + 2, y_atual - 12 - (linha_idx * 14), linha_texto, tamanho=8)
            x += largura_celula

        y_atual -= altura_linha + 2

    paginas = []
    nova_pagina(primeira=True)

    if relatorio_paciente:
        for idx, solicitacao in enumerate(relatorio_paciente):
            adicionar_linha_solicitacao(solicitacao, idx)
    else:
        texto(margem_x + 12, y_atual - 10, 'Nenhuma solicitacao encontrada para este paciente.', tamanho=11, cor=cor_muted)

    total_paginas = len(paginas)
    for pagina_idx, comandos in enumerate(paginas, start=1):
        comandos.append(comando_linha_pdf(margem_x, rodape_y + 12, margem_x + largura_util, rodape_y + 12, cor=cor_borda, espessura=1))
        comandos.append(comando_texto_pdf(margem_x, rodape_y - 2, f'Sistema de Regulacao - emitido em {data_geracao}', tamanho=9, cor=cor_muted))
        comandos.append(comando_texto_pdf(margem_x + largura_util - 90, rodape_y - 2, f'Pagina {pagina_idx}/{total_paginas}', fonte='F2', tamanho=9, cor=cor_muted))

    objetos = {
        1: '<< /Type /Catalog /Pages 2 0 R >>',
        3: '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        4: '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>',
        5: '<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>'
    }
    referencias_paginas = []
    numero_objeto = 6
    imagem_objeto = None
    if imagem_logo:
        imagem_bytes, imagem_largura, imagem_altura = imagem_logo
        imagem_objeto = numero_objeto
        numero_objeto += 1
        objetos[imagem_objeto] = {
            'header': (
                f'<< /Type /XObject /Subtype /Image /Width {imagem_largura} /Height {imagem_altura} '
                f'/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(imagem_bytes)} >>\nstream\n'
            ),
            'stream': imagem_bytes,
            'footer': '\nendstream'
        }

    for comandos in paginas:
        conteudo = '\n'.join(comandos)
        conteudo_bytes = conteudo.encode('latin-1', errors='replace')
        objeto_conteudo = numero_objeto
        objeto_pagina = numero_objeto + 1
        numero_objeto += 2
        objetos[objeto_conteudo] = f'<< /Length {len(conteudo_bytes)} >>\nstream\n{conteudo}\nendstream'
        recursos = '/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >>'
        if imagem_objeto is not None:
            recursos += f' /XObject << /Im1 {imagem_objeto} 0 R >>'
        recursos += ' >> '
        objetos[objeto_pagina] = (
            '<< /Type /Page /Parent 2 0 R '
            f'/MediaBox [0 0 {largura_pagina} {altura_pagina}] '
            f'{recursos}'
            f'/Contents {objeto_conteudo} 0 R >>'
        )
        referencias_paginas.append(f'{objeto_pagina} 0 R')

    objetos[2] = f'<< /Type /Pages /Kids [{' '.join(referencias_paginas)}] /Count {len(referencias_paginas)} >>'

    pdf = io.BytesIO()
    pdf.write(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = {}
    for numero in sorted(objetos):
        offsets[numero] = pdf.tell()
        pdf.write(f'{numero} 0 obj\n'.encode('latin-1'))
        valor = objetos[numero]
        if isinstance(valor, dict):
            pdf.write(valor['header'].encode('latin-1'))
            pdf.write(valor['stream'])
            pdf.write(valor['footer'].encode('latin-1'))
        else:
            pdf.write(valor.encode('latin-1'))
        pdf.write(b'\nendobj\n')

    xref_inicio = pdf.tell()
    total_objetos = max(objetos)
    pdf.write(f'xref\n0 {total_objetos + 1}\n'.encode('latin-1'))
    pdf.write(b'0000000000 65535 f \n')
    for numero in range(1, total_objetos + 1):
        offset = offsets.get(numero, 0)
        pdf.write(f'{offset:010} 00000 n \n'.encode('latin-1'))
    pdf.write(
        (
            f'trailer\n<< /Size {total_objetos + 1} /Root 1 0 R >>\n'
            f'startxref\n{xref_inicio}\n%%EOF'
        ).encode('latin-1')
    )
    return pdf.getvalue()


def rotular_especialidade_por_tipo(especialidade, tipo):
    especialidade = str(especialidade or '').strip()
    if (tipo or '').strip().upper() != 'CONSULTA' or not especialidade:
        return especialidade

    especialidade_upper = especialidade.upper()
    if especialidade_upper in {'CONSULTA', 'CONSULTAS'} or especialidade_upper.startswith('CONSULTA EM '):
        return especialidade
    return f'CONSULTA EM {especialidade}'


def gerar_pdf_termo_retirada_solicitacao(paciente_nome, paciente_id, especialidade, data_entrada, data_retirada, solicitacao_id=None):
    largura_pagina = 595
    altura_pagina = 842
    margem_x = 42
    largura_util = largura_pagina - (margem_x * 2)
    centro_x = margem_x + (largura_util / 2)
    data_geracao = datetime.now().strftime('%d/%m/%Y %H:%M')

    cor_primaria = (0.121, 0.466, 0.705)
    cor_primaria_escura = (0.082, 0.247, 0.396)
    cor_texto = (0.149, 0.164, 0.196)
    cor_muted = (0.420, 0.451, 0.482)
    cor_borda = (0.820, 0.843, 0.878)
    cor_fundo_box = (0.953, 0.965, 0.980)
    cor_branca = (1, 1, 1)

    comandos = []

    def adicionar(comando):
        comandos.append(comando)

    def texto(x, y, conteudo, fonte='F1', tamanho=11, cor=cor_texto):
        adicionar(comando_texto_pdf(x, y, conteudo, fonte=fonte, tamanho=tamanho, cor=cor))

    def linha(x1, y1, x2, y2, cor=cor_borda, espessura=1):
        adicionar(comando_linha_pdf(x1, y1, x2, y2, cor=cor, espessura=espessura))

    def caixa(x, y, largura, altura, cor_fundo=None, cor_borda=cor_borda, espessura=1):
        adicionar(comando_retangulo_pdf(x, y, largura, altura, cor_borda=cor_borda, cor_fundo=cor_fundo, espessura=espessura))

    especialidade = '' if especialidade is None else str(especialidade).strip()
    paciente_nome = '' if paciente_nome is None else str(paciente_nome).strip()
    paciente_id = formatar_identificador_paciente(paciente_id)
    data_entrada = formatar_data_br(data_entrada)
    data_retirada = formatar_data_br(data_retirada)
    numero_solicitacao = f'#{solicitacao_id}' if solicitacao_id is not None else ''

    # ── Cabeçalho ──────────────────────────────────────────────────────────
    caixa(margem_x, 734, largura_util, 68, cor_fundo=cor_primaria, cor_borda=cor_primaria)
    adicionar(comando_texto_centralizado_pdf(centro_x, 782, 'Secretaria Municipal de Saude de Fernando Pedroza', largura_util - 40, fonte='F2', tamanho=13, cor=(0.910, 0.949, 0.984)))
    adicionar(comando_texto_centralizado_pdf(centro_x, 757, 'Termo de Retirada de Requisicao', largura_util - 40, fonte='F2', tamanho=21, cor=cor_branca))
    if numero_solicitacao:
        adicionar(comando_texto_centralizado_pdf(centro_x, 741, f'Solicitacao {numero_solicitacao}', largura_util - 40, tamanho=10, cor=(0.910, 0.949, 0.984)))

    # ── Bloco Paciente (nome + ID) ─────────────────────────────────────────
    caixa(margem_x, 646, largura_util, 72, cor_fundo=cor_fundo_box, cor_borda=cor_borda)
    texto(margem_x + 14, 702, 'Paciente', fonte='F2', tamanho=11, cor=cor_muted)
    texto(margem_x + 14, 682, paciente_nome or '-', fonte='F2', tamanho=16, cor=cor_primaria_escura)
    texto(margem_x + 14, 661, f'ID do paciente: {paciente_id or "-"}', tamanho=10, cor=cor_muted)

    # ── Bloco Especialidade ────────────────────────────────────────────────
    caixa(margem_x, 574, largura_util, 56, cor_fundo=cor_branca, cor_borda=cor_borda)
    texto(margem_x + 14, 616, 'Especialidade', fonte='F2', tamanho=11, cor=cor_muted)
    texto(margem_x + 14, 595, especialidade or '-', fonte='F2', tamanho=14, cor=cor_primaria_escura)

    # ── Bloco Datas ────────────────────────────────────────────────────────
    caixa(margem_x, 482, largura_util, 76, cor_fundo=cor_fundo_box, cor_borda=cor_borda)
    texto(margem_x + 14, 542, 'Data de entrada da requisicao', fonte='F2', tamanho=11, cor=cor_muted)
    texto(margem_x + 14, 520, data_entrada or '-', fonte='F2', tamanho=15, cor=cor_primaria_escura)
    texto(margem_x + 300, 542, 'Data de retirada', fonte='F2', tamanho=11, cor=cor_muted)
    texto(margem_x + 300, 520, data_retirada or '-', fonte='F2', tamanho=15, cor=cor_primaria_escura)

    # ── Bloco Declaração + Assinaturas ─────────────────────────────────────
    caixa(margem_x, 248, largura_util, 218, cor_fundo=cor_fundo_box, cor_borda=cor_borda)
    declaracao = 'Declaro que recebi a devolucao da requisicao acima identificada e que estou ciente de que a retirada encerra a movimentacao desta solicitacao na Regulacao do Municipio de Fernando Pedroza.'
    linhas_decl = quebrar_linha_pdf(declaracao, limite=80)
    for i, linha_texto in enumerate(linhas_decl[:3]):
        texto(margem_x + 14, 450 - (i * 16), linha_texto, fonte='F2', tamanho=10.5, cor=cor_texto)
    texto(margem_x + 14, 406, 'Assinaturas', fonte='F2', tamanho=12, cor=cor_primaria_escura)
    texto(margem_x + 14, 382, 'Tecnico da Secretaria', tamanho=10, cor=cor_muted)
    texto(margem_x + 320, 382, 'Paciente', tamanho=10, cor=cor_muted)
    linha(margem_x + 14, 358, margem_x + 258, 358, cor=cor_primaria_escura, espessura=1)
    linha(margem_x + 300, 358, margem_x + largura_util - 14, 358, cor=cor_primaria_escura, espessura=1)
    texto(margem_x + 14, 342, 'Nome por extenso', tamanho=9, cor=cor_muted)
    texto(margem_x + 300, 342, 'Nome por extenso', tamanho=9, cor=cor_muted)
    linha(margem_x + 14, 322, margem_x + 258, 322, cor=cor_borda, espessura=1)
    linha(margem_x + 300, 322, margem_x + largura_util - 14, 322, cor=cor_borda, espessura=1)

    # ── Rodapé ─────────────────────────────────────────────────────────────
    texto(margem_x + 14, 228, f'Documento emitido em {data_geracao}', tamanho=9, cor=cor_muted)
    texto(margem_x + 14, 212, 'Preencher as assinaturas e arquivar junto ao processo administrativo da requisicao.', tamanho=9, cor=cor_muted)

    objetos = {
        1: '<< /Type /Catalog /Pages 2 0 R >>',
        3: '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        4: '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>',
        5: '<< /Type /Font /Subtype /Type1 /BaseFont /Courier >>'
    }

    conteudo = '\n'.join(comandos)
    conteudo_bytes = conteudo.encode('latin-1', errors='replace')
    objetos[6] = f'<< /Length {len(conteudo_bytes)} >>\nstream\n{conteudo}\nendstream'
    objetos[7] = (
        '<< /Type /Page /Parent 2 0 R '
        f'/MediaBox [0 0 {largura_pagina} {altura_pagina}] '
        '/Resources << /Font << /F1 3 0 R /F2 4 0 R /F3 5 0 R >> >> '
        '/Contents 6 0 R >>'
    )
    objetos[2] = '<< /Type /Pages /Kids [7 0 R] /Count 1 >>'

    pdf = io.BytesIO()
    pdf.write(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')

    offsets = {}
    for numero in sorted(objetos):
        offsets[numero] = pdf.tell()
        pdf.write(f'{numero} 0 obj\n'.encode('latin-1'))
        pdf.write(objetos[numero].encode('latin-1'))
        pdf.write(b'\nendobj\n')

    xref_inicio = pdf.tell()
    total_objetos = max(objetos)
    pdf.write(f'xref\n0 {total_objetos + 1}\n'.encode('latin-1'))
    pdf.write(b'0000000000 65535 f \n')

    for numero in range(1, total_objetos + 1):
        offset = offsets.get(numero, 0)
        pdf.write(f'{offset:010} 00000 n \n'.encode('latin-1'))

    pdf.write(
        (
            f'trailer\n<< /Size {total_objetos + 1} /Root 1 0 R >>\n'
            f'startxref\n{xref_inicio}\n%%EOF'
        ).encode('latin-1')
    )

    return pdf.getvalue()

app.jinja_env.filters['formatar_data'] = formatar_data_br
app.jinja_env.filters['formatar_endereco_lista'] = formatar_endereco_lista
app.jinja_env.filters['formatar_documento'] = formatar_identificador_paciente
app.jinja_env.filters['formatar_sus'] = formatar_sus
app.jinja_env.filters['rotular_especialidade_por_tipo'] = rotular_especialidade_por_tipo

@app.route('/healthz')
def healthz():
    return 'ok', 200


@app.route('/login', methods=['GET', 'POST'])
def login():
    if usuario_logado():
        return redirect(url_for('index'))

    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        senha = request.form.get('senha', '')

        conn = conectar()
        c = conn.cursor()
        c.execute(
            'SELECT id, nome, username, senha_hash, perfil, ativo, especialidades_permitidas FROM usuario WHERE username = %s',
            (username,)
        )
        usuario = c.fetchone()
        conn.close()

        if not usuario:
            flash('Usuário ou senha inválidos.', 'danger')
            return render_template('login.html')

        if not usuario[5]:
            flash('Usuário inativo. Contate um administrador.', 'warning')
            return render_template('login.html')

        if not check_password_hash(usuario[3], senha):
            flash('Usuário ou senha inválidos.', 'danger')
            return render_template('login.html')

        session['usuario_id'] = usuario[0]
        session['usuario_nome'] = usuario[1]
        session['usuario_username'] = usuario[2]
        session['usuario_perfil'] = usuario[4]
        session['usuario_especialidades'] = desserializar_especialidades(usuario[6])
        flash(f'Bem-vindo, {usuario[1]}!', 'success')
        return redirect(url_for('index'))

    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('Sessão encerrada com sucesso.', 'info')
    return redirect(url_for('login'))

def especialidade_da_solicitacao(cursor, solicitacao_id):
    if especialidades_permitidas() is None:
        return None
    cursor.execute('SELECT especialidade FROM solicitacao WHERE id = %s', (solicitacao_id,))
    linha = cursor.fetchone()
    return linha[0] if linha else ''

def sql_lista_especialidades():
    permitidas = especialidades_permitidas() or []
    itens = ', '.join("'" + e.replace("'", "''").replace('%', '%%') + "'" for e in permitidas)
    return f"({itens or chr(39) * 2})"

def filtro_setor(alias):
    if especialidades_permitidas() is None:
        return ''
    return f" AND UPPER(TRIM(COALESCE({alias}.especialidade, ''))) IN {sql_lista_especialidades()}"

def consultar_solicitacoes(cpf, sus, especialidade, prioridade, status):
    especialidade_normalizada = normalizar_texto_busca(especialidade)
    mostrar_tipos_radiografia = 'RADIOGRAFIA' in especialidade_normalizada
    status_upper = status.upper()
    modo_urgencia_em_espera = (
        status_upper == 'URGENTE' and
        not cpf and
        not sus and
        not especialidade and
        not prioridade
    )

    if modo_urgencia_em_espera:
        query = f'''
            SELECT
                p.id,
                p.nome,
                s.especialidade,
                s.prioridade,
                s.status,
                s.data_solicitacao,
                s.data_entrada,
                0 AS retorno_agendado_count,
                p.oncologico,
                s.tipo,
                s.conclusao,
                p.nome_mae
            FROM solicitacao s
            INNER JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.status) = 'URGENTE'
              AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')
              {filtro_setor('s')}
            ORDER BY s.data_entrada DESC, s.data_solicitacao DESC
        '''
        conn = conectar()
        c = conn.cursor()
        c.execute(query)
        solicitacoes = c.fetchall()
        conn.close()
        return solicitacoes, True, False, 0, []

    usar_data_urgencia = bool(especialidade and status)
    ultima_data_expr = 'MAX(s.data_entrada) AS ultima_data_entrada'
    tipos_radiografia_expr = "NULL AS tipos_radiografia"
    params = []
    cpf_normalizado = normalizar_documento(cpf)
    sus_normalizado = normalizar_documento(sus)

    if mostrar_tipos_radiografia:
        tipos_radiografia_expr = f'''
            (
                SELECT STRING_AGG(sr.especialidade, '||' ORDER BY sr.data_entrada DESC, sr.id DESC)
                FROM solicitacao sr
                WHERE sr.paciente_id = p.id
                  AND translate(UPPER(COALESCE(sr.especialidade, '')),
                        'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ',
                        'AAAAAEEEEIIIIOOOOOUUUUC') LIKE '%RADIOGRAFIA%'
                  AND UPPER(COALESCE(sr.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
                  {filtro_setor('sr')}
            ) AS tipos_radiografia
        '''

    if usar_data_urgencia:
        ultima_data_expr = f'''
            COALESCE(
                (
                    SELECT MAX(su.data_solicitacao)
                    FROM solicitacao su
                    WHERE su.paciente_id = p.id
                      AND su.especialidade LIKE %s
                      AND UPPER(su.status) LIKE '%%URGENTE%%'
                      AND UPPER(COALESCE(su.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
                      {filtro_setor('su')}
                ),
                MAX(s.data_entrada)
            ) AS ultima_data_entrada
        '''
        params.append(f"%{especialidade}%")

    exige_solicitacao_setor = ''
    if especialidades_permitidas() is not None:
        exige_solicitacao_setor = 'AND EXISTS (SELECT 1 FROM solicitacao ss WHERE ss.paciente_id = p.id' + filtro_setor('ss') + ')'

    query = f'''
        SELECT
            p.id,
            p.nome,
            COUNT(s.id) AS total_solicitacoes,
            {ultima_data_expr},
            (
                SELECT s2.status
                FROM solicitacao s2
                WHERE s2.paciente_id = p.id
                  AND UPPER(COALESCE(s2.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
                  {filtro_setor('s2')}
                ORDER BY s2.data_entrada DESC, s2.status ASC
                LIMIT 1
            ) AS status_atual,
            (
                SELECT COUNT(1)
                FROM solicitacao sr
                WHERE sr.paciente_id = p.id
                  AND UPPER(COALESCE(sr.status, '')) = 'RETORNO'
                  AND TRIM(COALESCE(sr.data_retorno, '')) <> ''
                  AND UPPER(COALESCE(sr.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
                  {filtro_setor('sr')}
            ) AS retorno_agendado_count,
            {tipos_radiografia_expr},
            p.oncologico,
            p.nome_mae
        FROM paciente p
        LEFT JOIN solicitacao s ON s.paciente_id = p.id AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO'){filtro_setor('s')}
        WHERE 1=1
        {exige_solicitacao_setor}
    '''

    filtros_id = []
    if cpf_normalizado:
        filtros_id.append("regexp_replace(COALESCE(p.id, ''), '\\D', '', 'g') LIKE %s")
        params.append(f"%{cpf_normalizado}%")
    if sus_normalizado:
        filtros_id.append("regexp_replace(COALESCE(p.id, ''), '\\D', '', 'g') LIKE %s")
        params.append(f"%{sus_normalizado}%")
    if filtros_id:
        query += ' AND (' + ' OR '.join(filtros_id) + ')'
    if especialidade:
        query += " AND (p.nome ILIKE %s OR EXISTS (SELECT 1 FROM solicitacao sx WHERE sx.paciente_id = p.id AND sx.especialidade LIKE %s AND UPPER(COALESCE(sx.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')))"
        params.append(f"%{especialidade}%")
        params.append(f"%{especialidade}%")
    if prioridade:
        query += " AND EXISTS (SELECT 1 FROM solicitacao sx WHERE sx.paciente_id = p.id AND sx.prioridade LIKE %s AND UPPER(COALESCE(sx.conclusao, '')) NOT IN ('CANCELADO', 'OBITO'))"
        params.append(f"%{prioridade}%")
    if status:
        query += " AND EXISTS (SELECT 1 FROM solicitacao sx WHERE sx.paciente_id = p.id AND sx.status LIKE %s AND UPPER(COALESCE(sx.conclusao, '')) NOT IN ('CANCELADO', 'OBITO'))"
        params.append(f"%{status}%")
    query += ' GROUP BY p.id, p.nome, p.oncologico, p.nome_mae ORDER BY p.nome ASC'

    conn = conectar()
    c = conn.cursor()
    c.execute(query, params)
    solicitacoes = c.fetchall()

    query_retorno = f'''
        SELECT
            s.id,
            p.id,
            p.nome,
            s.especialidade,
            s.prioridade,
            s.status,
            s.data_solicitacao,
            s.data_entrada,
            s.data_retorno
        FROM solicitacao s
        INNER JOIN paciente p ON p.id = s.paciente_id
        WHERE UPPER(COALESCE(s.status, '')) = 'RETORNO'
          AND TRIM(COALESCE(s.data_retorno, '')) <> ''
          {filtro_setor('s')}
    '''
    params_retorno = []
    filtros_retorno = []

    if cpf_normalizado:
        filtros_retorno.append("regexp_replace(COALESCE(p.id, ''), '\\D', '', 'g') LIKE %s")
        params_retorno.append(f"%{cpf_normalizado}%")
    if sus_normalizado:
        filtros_retorno.append("regexp_replace(COALESCE(p.id, ''), '\\D', '', 'g') LIKE %s")
        params_retorno.append(f"%{sus_normalizado}%")
    if especialidade:
        filtros_retorno.append("(p.nome ILIKE %s OR s.especialidade LIKE %s)")
        params_retorno.append(f"%{especialidade}%")
        params_retorno.append(f"%{especialidade}%")
    if prioridade:
        filtros_retorno.append("s.prioridade LIKE %s")
        params_retorno.append(f"%{prioridade}%")
    if status:
        filtros_retorno.append("s.status LIKE %s")
        params_retorno.append(f"%{status}%")

    if filtros_retorno:
        query_retorno += ' AND ' + ' AND '.join(filtros_retorno)

    query_retorno += ' ORDER BY s.data_retorno ASC, s.data_entrada DESC'
    c.execute(query_retorno, params_retorno)
    retorno_agendado_registros = c.fetchall()
    conn.close()

    return solicitacoes, False, mostrar_tipos_radiografia, len(retorno_agendado_registros), retorno_agendado_registros

def listar_especialidades(categoria=None, full=False):
    conn = conectar()
    c = conn.cursor()
    query = '''
        SELECT valor, categoria
        FROM sugestao_solicitacao
        WHERE tipo = 'especialidade'
            AND TRIM(valor) <> ''
    '''
    params = []
    if categoria in ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA'):
        query += '''
            AND (categoria = %s OR categoria IS NULL)
        '''
        params.append(categoria)
    query += ' ORDER BY valor'
    c.execute(query, params)
    resultados = c.fetchall()
    conn.close()

    if full:
        return [
            {
                'valor': r[0],
                'categoria': (r[1] or '').strip().upper()
            }
            for r in resultados if r and r[0]
        ]
    return [r[0] for r in resultados if r and r[0]]

def buscar_sigtap_por_termo(termo, limit=20):
    termo_normalizado = normalizar_texto_busca(termo)
    if len(termo_normalizado) < 2:
        return []
    try:
        limit = max(0, min(30, int(limit)))
    except (TypeError, ValueError):
        limit = 20
    if limit == 0:
        return []

    codigo_prefixo = re.sub(r'\D', '', termo_normalizado)
    codigo_filtro = f'{codigo_prefixo}%' if codigo_prefixo else '!%'
    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT codigo, descricao
        FROM sigtap_procedimento
        WHERE codigo LIKE %s
           OR POSITION(%s IN descricao_busca) > 0
        ORDER BY CASE WHEN codigo LIKE %s THEN 0 ELSE 1 END, codigo
        LIMIT %s
        ''',
        (codigo_filtro, termo_normalizado, codigo_filtro, limit)
    )
    resultados = c.fetchall()
    conn.close()
    return [
        f'{codigo} - {descricao}'
        for codigo, descricao in resultados
        if codigo and descricao
    ]

def buscar_sigtap_exatos(valores):
    valores_sigtap = [
        valor.strip().upper()
        for valor in valores
        if re.match(r'^\d{10}\s+-\s+\S', (valor or '').strip())
    ]
    if not valores_sigtap:
        return set()

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT codigo || ' - ' || UPPER(descricao)
        FROM sigtap_procedimento
        WHERE codigo || ' - ' || UPPER(descricao) = ANY(%s)
        ''',
        (valores_sigtap,)
    )
    resultados = c.fetchall()
    conn.close()
    return {resultado[0] for resultado in resultados if resultado and resultado[0]}

SISTEMAS_INSERCAO_PADRAO = [
    'COPIRN',
    'REGULA RN',
    'REGULA CIRURGIA',
    'SISREG',
    'SOLICITA LMEEC',
    'SMS FERNANDO PEDROZA',
    'CONVÊNIO',
]

def listar_sistemas_insercao():
    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT DISTINCT TRIM(valor) AS valor
        FROM sugestao_solicitacao
        WHERE tipo = 'sistema_insercao'
          AND TRIM(valor) <> ''
        ORDER BY valor
        '''
    )
    resultados = c.fetchall()
    conn.close()

    catalogo = [r[0] for r in resultados if r and r[0]]
    return sorted(set(SISTEMAS_INSERCAO_PADRAO + catalogo))

def listar_sistemas_insercao_catalogo():
    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT DISTINCT TRIM(valor) AS valor
        FROM sugestao_solicitacao
        WHERE tipo = 'sistema_insercao'
          AND TRIM(valor) <> ''
        ORDER BY valor
        '''
    )
    resultados = c.fetchall()
    conn.close()
    return [r[0] for r in resultados if r and r[0]]

CATALOGOS_SOLICITANTE = {
    'profissional_solicitante': 'Profissional solicitante',
    'ocupacao': 'Ocupação',
    'unidade_solicitante': 'Unidade solicitante',
}

def listar_catalogo_solicitante(tipo):
    if tipo not in CATALOGOS_SOLICITANTE:
        return []
    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT TRIM(valor) AS valor,
               COALESCE(categoria, '') AS ocupacao,
               COALESCE(conselho_profissional, '') AS conselho_profissional,
               COALESCE(numero_conselho, '') AS numero_conselho
        FROM sugestao_solicitacao
        WHERE tipo = %s
          AND TRIM(valor) <> ''
        ORDER BY valor
        ''',
        (tipo,)
    )
    resultados = c.fetchall()
    conn.close()
    return [
        {
            'valor': r[0],
            'ocupacao': r[1],
            'conselho_profissional': r[2],
            'numero_conselho': r[3],
        }
        for r in resultados if r and r[0]
    ]

def localizar_profissional_duplicado(c, nome, conselho, numero_conselho, excluir_valor=None):
    nome_normalizado = normalizar_texto_busca(nome)
    conselho_normalizado = re.sub(r'\W', '', normalizar_texto_busca(conselho))
    numero_normalizado = re.sub(r'\D', '', numero_conselho or '')

    c.execute(
        '''
        SELECT TRIM(valor), COALESCE(categoria, ''),
               COALESCE(conselho_profissional, ''),
               COALESCE(numero_conselho, '')
        FROM sugestao_solicitacao
        WHERE tipo = 'profissional_solicitante'
        ''',
    )
    for valor, ocupacao, conselho_cadastrado, numero_cadastrado in c.fetchall():
        if excluir_valor and normalizar_texto_busca(valor) == normalizar_texto_busca(excluir_valor):
            continue
        nome_cadastrado = normalizar_texto_busca(valor)
        conselho_cadastrado_normalizado = re.sub(r'\W', '', normalizar_texto_busca(conselho_cadastrado))
        numero_cadastrado_normalizado = re.sub(r'\D', '', numero_cadastrado or '')
        if nome_cadastrado == nome_normalizado:
            return {
                'valor': valor,
                'ocupacao': ocupacao,
                'conselho_profissional': conselho_cadastrado,
                'numero_conselho': numero_cadastrado,
                'motivo': 'nome',
            }
        if (
            numero_normalizado
            and numero_cadastrado_normalizado == numero_normalizado
            and conselho_normalizado == conselho_cadastrado_normalizado
        ):
            return {
                'valor': valor,
                'ocupacao': ocupacao,
                'conselho_profissional': conselho_cadastrado,
                'numero_conselho': numero_cadastrado,
                'motivo': 'registro',
            }
    return None

def formatar_ocupacao_profissional(profissional):
    if not profissional:
        return ''
    ocupacao = (profissional.get('ocupacao') or '').strip()
    conselho = (profissional.get('conselho_profissional') or '').strip()
    numero_conselho = (profissional.get('numero_conselho') or '').strip()
    identificacao_conselho = conselho
    if conselho and numero_conselho:
        identificacao_conselho = f'{conselho}: {numero_conselho}'
    return ' | '.join(parte for parte in (ocupacao, identificacao_conselho) if parte)

def listar_sugestoes_endereco(tipo):
    if tipo not in ('rua', 'bairro'):
        return []

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT DISTINCT TRIM(valor) AS valor
        FROM sugestao_endereco
        WHERE tipo = %s
          AND TRIM(valor) <> ''
        ORDER BY valor
        ''',
        (tipo,)
    )
    resultados = c.fetchall()
    conn.close()
    return [r[0] for r in resultados if r and r[0]]

def montar_paginas_visiveis(pagina_atual, total_paginas, alcance=2):
    if total_paginas <= 1:
        return [1]

    paginas = {1, total_paginas}
    inicio = max(1, pagina_atual - alcance)
    fim = min(total_paginas, pagina_atual + alcance)

    for numero in range(inicio, fim + 1):
        paginas.add(numero)

    paginas_ordenadas = sorted(paginas)
    paginas_visiveis = []
    anterior = None

    for numero in paginas_ordenadas:
        if anterior is not None and numero - anterior > 1:
            paginas_visiveis.append(None)
        paginas_visiveis.append(numero)
        anterior = numero

    return paginas_visiveis

def normalizar_url_retorno(url_retorno, fallback='/'):
    url_retorno = (url_retorno or '').strip()
    if not url_retorno:
        return fallback

    parsed = urlparse(url_retorno)
    # Evita redirecionamento externo: aceita apenas caminhos relativos internos
    if parsed.scheme or parsed.netloc:
        return fallback

    caminho = parsed.path or ''
    if not caminho.startswith('/') or caminho.startswith('//'):
        return fallback

    return url_retorno

def paginar_registros(registros, pagina_atual, itens_por_pagina=30):
    total_registros = len(registros)
    total_paginas = max(1, (total_registros + itens_por_pagina - 1) // itens_por_pagina)

    if pagina_atual < 1:
        pagina_atual = 1
    if pagina_atual > total_paginas:
        pagina_atual = total_paginas

    inicio = (pagina_atual - 1) * itens_por_pagina
    fim = inicio + itens_por_pagina
    registros_paginados = registros[inicio:fim]

    inicio_exibicao = inicio + 1 if total_registros else 0
    fim_exibicao = min(fim, total_registros) if total_registros else 0

    return {
        'registros': registros_paginados,
        'pagina_atual': pagina_atual,
        'total_paginas': total_paginas,
        'total_registros': total_registros,
        'itens_por_pagina': itens_por_pagina,
        'inicio_exibicao': inicio_exibicao,
        'fim_exibicao': fim_exibicao,
        'paginas_visiveis': montar_paginas_visiveis(pagina_atual, total_paginas),
    }

def permite_replicar_solicitacao(tipo, especialidade):
    if perfil_setor():
        return True
    tipo_normalizado = (tipo or '').strip().upper()
    if tipo_normalizado == 'FISIOTERAPIA':
        return True
    if tipo_normalizado != 'EXAME':
        return False

    especialidade_normalizada = normalizar_texto_busca(especialidade)
    termos_permitidos = (
        'ANATOMOPATOLOGICO',
        'ANATOMOPATOLÓGICO',
        'EXAMES LABORATORIAIS',
        'EXAME LABORATORIAL',
        'LABORATORIAL',
    )
    return any(termo in especialidade_normalizada for termo in termos_permitidos)

def eh_data_futura(data_str):
    """
    Verifica se uma data está no futuro.
    data_str deve estar no formato ISO (YYYY-MM-DD)
    """
    if not data_str:
        return False
    
    try:
        data = datetime.strptime(data_str, '%Y-%m-%d').date()
        hoje = datetime.now().date()
        return data > hoje
    except (ValueError, TypeError):
        return False

def verificar_solicitacao_duplicada(paciente_id, tipo, especialidade):
    """
    Verifica se existe solicitação duplicada para o mesmo paciente, tipo e especialidade.
    Retorna dict com duplicatas encontradas ou None.
    """
    if not paciente_id or not tipo or not especialidade:
        return None
    
    conn = conectar()
    c = conn.cursor()
    
    # Busca solicitações com mesmo paciente, tipo e especialidade
    c.execute(
        '''
        SELECT id, status, data_realizacao, data_entrada, data_solicitacao
        FROM solicitacao
        WHERE paciente_id = %s 
          AND tipo = %s 
          AND especialidade = %s
        ORDER BY data_solicitacao DESC, id DESC
        LIMIT 5
        ''',
        (paciente_id, tipo, especialidade)
    )
    
    duplicatas = c.fetchall()
    conn.close()
    
    if not duplicatas:
        return None
    
    # Formata os dados para retornar ao cliente
    resultado = {
        'encontradas': True,
        'total': len(duplicatas),
        'solicitacoes': []
    }
    
    for solicitacao in duplicatas:
        resultado['solicitacoes'].append({
            'id': solicitacao[0],
            'status': solicitacao[1],
            'data_realizacao': formatar_data_br(solicitacao[2]),
            'data_entrada': formatar_data_br(solicitacao[3]),
            'data_solicitacao': formatar_data_br(solicitacao[4]),
            'executada': solicitacao[1] == 'EXECUTADO' or solicitacao[2] is not None
        })
    
    return resultado

@app.route('/api/verificar_solicitacao_duplicada', methods=['POST'])
def api_verificar_solicitacao_duplicada():
    """Rota AJAX para verificar solicitação duplicada antes de criar"""
    try:
        paciente_id = request.json.get('paciente_id', '').strip()
        tipo = request.json.get('tipo', '').strip()
        especialidade = request.json.get('especialidade', '').strip()
        
        if not paciente_id or not tipo or not especialidade:
            return jsonify({'encontradas': False}), 200
        
        # Resolve o ID do paciente
        paciente_id_resolvido = resolver_id_paciente(paciente_id)
        if not paciente_id_resolvido:
            return jsonify({'encontradas': False}), 200
        
        resultado = verificar_solicitacao_duplicada(paciente_id_resolvido, tipo, especialidade)
        
        if resultado:
            return jsonify(resultado), 200
        else:
            return jsonify({'encontradas': False}), 200
            
    except Exception as e:
        return jsonify({'erro': str(e)}), 500

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/pacientes')
def pacientes():
    origem_retorno = normalizar_url_retorno(request.args.get('next'), fallback=url_for('index'))
    pacientes_por_pagina = 30
    pagina = request.args.get('pagina', 1, type=int) or 1
    if pagina < 1:
        pagina = 1

    conn = conectar()
    c = conn.cursor()

    c.execute('SELECT COUNT(*) FROM paciente')
    total_pacientes = c.fetchone()[0]
    total_paginas = max(1, (total_pacientes + pacientes_por_pagina - 1) // pacientes_por_pagina)

    if pagina > total_paginas:
        pagina = total_paginas

    offset = (pagina - 1) * pacientes_por_pagina
    c.execute(
        '''SELECT id, nome, nascimento, telefone, endereco, sus, data_obito,
                  oncologico, sexo, hipertensao, diabetes, nome_mae, nome_pai, telefone2
           FROM paciente
           ORDER BY nome ASC
           LIMIT %s OFFSET %s''',
        (pacientes_por_pagina, offset)
    )
    pacientes = c.fetchall()
    conn.close()

    return render_template(
        'pacientes.html',
        pacientes=pacientes,
        origem_retorno=origem_retorno,
        pagina_atual=pagina,
        total_paginas=total_paginas,
        total_pacientes=total_pacientes,
        paginas_visiveis=montar_paginas_visiveis(pagina, total_paginas),
    )

@app.route('/api/consultar_cadsus')
def api_consultar_cadsus():
    if not usuario_logado():
        return jsonify({'sucesso': False, 'mensagem': 'Não autenticado'}), 401

    cpf = normalizar_documento(request.args.get('cpf', ''))
    if not cpf:
        return jsonify({'sucesso': False, 'mensagem': 'Informe um CPF válido.'}), 400

    dados = consultar_cadsus_por_cpf(cpf)
    if not dados:
        return jsonify({
            'sucesso': False,
            'mensagem': 'Não foi possível consultar o Cadsus. Configure CADSUS_API_URL e, se necessário, CADSUS_API_TOKEN.'
        }), 404

    return jsonify({'sucesso': True, 'dados': dados})


@app.route('/novo_paciente', methods=['GET', 'POST'])
def novo_paciente():
    origem_retorno = normalizar_url_retorno(
        request.form.get('next') or request.args.get('next'),
        fallback=url_for('pacientes')
    )
    if request.method == 'POST':
        cpf_input = request.form.get('cpf', '').strip()
        sus_input = request.form.get('sus', '').strip()
        cpf = normalizar_documento(cpf_input)
        sus = normalizar_documento(sus_input)
        nome = request.form.get('nome', '').strip().upper()
        nome_mae_desconhecido = request.form.get('nome_mae_desconhecido') == 'on'
        nome_pai_desconhecido = request.form.get('nome_pai_desconhecido') == 'on'
        nome_mae = 'DESCONHECIDO' if nome_mae_desconhecido else request.form.get('nome_mae', '').strip().upper()
        nome_pai = 'DESCONHECIDO' if nome_pai_desconhecido else request.form.get('nome_pai', '').strip().upper()
        nascimento_raw = request.form.get('nascimento', '')
        nascimento = normalizar_data_para_iso(nascimento_raw)
        sexo = request.form.get('sexo', '').strip().upper()
        telefone = request.form.get('telefone', '').strip()
        oncologico = request.form.get('oncologico') == 'on'
        hipertensao = request.form.get('hipertensao') == 'on'
        diabetes = request.form.get('diabetes') == 'on'

        rua = request.form.get('rua', '').strip().upper()
        numero = request.form.get('numero', '').strip()
        bairro = request.form.get('bairro', '').strip().upper()
        sem_numero = request.form.get('sem_numero') == 'on'
        endereco = request.form.get('endereco', '').strip().upper()

        if not endereco and (rua or numero or bairro or sem_numero):
            endereco = montar_endereco(rua, numero, bairro, sem_numero=sem_numero)

        form_data = {
            'cpf': cpf_input,
            'sus': sus_input,
            'nome': nome,
            'nome_mae': '' if nome_mae_desconhecido else nome_mae,
            'nome_pai': '' if nome_pai_desconhecido else nome_pai,
            'nome_mae_desconhecido': nome_mae_desconhecido,
            'nome_pai_desconhecido': nome_pai_desconhecido,
            'nascimento': nascimento_raw,
            'sexo': sexo,
            'telefone': telefone,
            'oncologico': oncologico,
            'hipertensao': hipertensao,
            'diabetes': diabetes,
            'rua': rua,
            'numero': numero,
            'bairro': bairro,
            'sem_numero': sem_numero,
            'endereco': endereco,
        }

        ruas_catalogo = listar_sugestoes_endereco('rua')
        bairros_catalogo = listar_sugestoes_endereco('bairro')

        campos_obrigatorios = {
            'cpf': cpf,
            'sus': sus,
            'nome': nome,
            'nome_mae': nome_mae,
            'nome_pai': nome_pai,
            'nascimento': nascimento,
            'sexo': sexo,
            'telefone': telefone,
            'rua': rua,
            'numero': numero if not sem_numero else 'S/N',
            'bairro': bairro,
        }

        campos_vazios = [campo for campo, valor in campos_obrigatorios.items() if not valor]
        if campos_vazios:
            flash('Preencha todos os campos obrigatórios antes de salvar o paciente.', 'warning')
            return render_template('novo_paciente.html', form_data=form_data, ruas=ruas_catalogo, bairros=bairros_catalogo, origem_retorno=origem_retorno)

        if sexo not in ('FEMININO', 'MASCULINO', 'OUTRO'):
            flash('Selecione uma opção válida para o sexo do paciente.', 'warning')
            return render_template('novo_paciente.html', form_data=form_data, ruas=ruas_catalogo, bairros=bairros_catalogo, origem_retorno=origem_retorno)

        paciente_existente = buscar_paciente_existente_por_documentos(cpf=cpf, sus=sus)
        if paciente_existente:
            flash(
                f'Paciente já existe no sistema (ID: {formatar_identificador_paciente(paciente_existente[0])} - {paciente_existente[1]}).',
                'danger'
            )
            return render_template('novo_paciente.html', form_data=form_data, ruas=ruas_catalogo, bairros=bairros_catalogo, origem_retorno=origem_retorno)

        # Prioridade: se CPF preenchido, usar como id; senão, usar SUS
        id = formatar_identificador_paciente(cpf) if cpf else sus
        conn = conectar()
        c = conn.cursor()

        try:
            c.execute(
                "INSERT INTO paciente (id, nome, nascimento, telefone, endereco, sus, oncologico, sexo, hipertensao, diabetes, nome_mae, nome_pai) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (id, nome, nascimento, telefone, endereco, sus if sus else None, oncologico, sexo, hipertensao, diabetes, nome_mae or None, nome_pai or None)
            )
            # Salva ruas e bairros novos como sugestões para futuros cadastros.
            if rua and rua not in ruas_catalogo:
                c.execute(
                    'INSERT INTO sugestao_endereco (tipo, valor) VALUES (%s, %s) ON CONFLICT DO NOTHING',
                    ('rua', rua)
                )
            if bairro and bairro not in bairros_catalogo:
                c.execute(
                    'INSERT INTO sugestao_endereco (tipo, valor) VALUES (%s, %s) ON CONFLICT DO NOTHING',
                    ('bairro', bairro)
                )
            conn.commit()
        except Exception:
            conn.rollback()
            conn.close()
            flash('Não foi possível cadastrar o paciente. Verifique os dados e tente novamente.', 'danger')
            return render_template('novo_paciente.html', form_data=form_data, ruas=ruas_catalogo, bairros=bairros_catalogo, origem_retorno=origem_retorno)
        conn.close()
        flash('Paciente cadastrado com sucesso!', 'success')
        return redirect(url_for('novo_paciente', next=origem_retorno))
    return render_template(
        'novo_paciente.html',
        ruas=listar_sugestoes_endereco('rua'),
        bairros=listar_sugestoes_endereco('bairro'),
        origem_retorno=origem_retorno,
    )

@app.route('/admin/endereco-sugestao', methods=['POST'])
@login_required_admin
def adicionar_sugestao_endereco_admin():
    tipo = request.form.get('tipo', '').strip().lower()
    valor = request.form.get('valor', '').strip().upper()

    if tipo not in ('rua', 'bairro'):
        flash('Tipo de sugestão inválido.', 'warning')
        return redirect(url_for('admin_catalogos'))

    if not valor:
        flash('Informe o valor para adicionar ao catálogo.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    c.execute(
        'INSERT INTO sugestao_endereco (tipo, valor) VALUES (%s, %s) ON CONFLICT DO NOTHING',
        (tipo, valor)
    )
    inseriu = c.rowcount > 0
    conn.commit()
    conn.close()

    if inseriu:
        mensagem_tipo = 'Bairro adicionado' if tipo == 'bairro' else 'Rua adicionada'
        flash(f'{mensagem_tipo} com sucesso ao catálogo.', 'success')
    else:
        flash(f'Esse {tipo} já existe no catálogo.', 'info')

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/endereco-sugestao/editar', methods=['POST'])
@login_required_admin
def editar_sugestao_endereco_admin():
    tipo = request.form.get('tipo', '').strip().lower()
    valor_atual = request.form.get('valor_atual', '').strip().upper()
    valor_novo = request.form.get('valor_novo', '').strip().upper()

    if tipo not in ('rua', 'bairro'):
        flash('Tipo de sugestão inválido.', 'warning')
        return redirect(url_for('admin_catalogos'))

    if not valor_atual or not valor_novo:
        flash('Informe o valor atual e o novo valor para editar.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    try:
        c.execute(
            '''
            UPDATE sugestao_endereco
            SET valor = %s
            WHERE tipo = %s AND valor = %s
            ''',
            (valor_novo, tipo, valor_atual)
        )
        if c.rowcount == 0:
            flash('Registro não encontrado para edição.', 'warning')
        else:
            conn.commit()
            flash('Sugestão de endereço atualizada com sucesso.', 'success')
    except Exception:
        conn.rollback()
        flash('Não foi possível atualizar a sugestão. O valor já pode existir no catálogo.', 'warning')
    finally:
        conn.close()

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/endereco-sugestao/excluir', methods=['POST'])
@login_required_admin
def excluir_sugestao_endereco_admin():
    tipo = request.form.get('tipo', '').strip().lower()
    valor = request.form.get('valor', '').strip().upper()

    if tipo not in ('rua', 'bairro') or not valor:
        flash('Dados inválidos para excluir a sugestão.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        DELETE FROM sugestao_endereco
        WHERE tipo = %s AND valor = %s
        ''',
        (tipo, valor)
    )
    conn.commit()
    conn.close()

    if c.rowcount > 0:
        flash('Sugestão de endereço removida com sucesso.', 'success')
    else:
        flash('Sugestão não encontrada.', 'warning')

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/especialidade/editar', methods=['POST'])
@login_required_admin
def editar_especialidade_admin():
    valor_atual = request.form.get('valor_atual', '').strip().upper()
    categoria_atual = request.form.get('categoria_atual', '').strip().upper() or None
    valor_novo = request.form.get('valor_novo', '').strip().upper()
    categoria_nova = request.form.get('categoria_nova', '').strip().upper()

    if not valor_atual or not valor_novo or categoria_nova not in ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA'):
        flash('Informe a especialidade e selecione a categoria correta.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    try:
        c.execute(
            '''
            UPDATE sugestao_solicitacao
            SET valor = %s, categoria = %s
            WHERE tipo = 'especialidade'
              AND valor = %s
            ''',
            (valor_novo, categoria_nova, valor_atual)
        )
        if c.rowcount == 0:
            flash('Especialidade não encontrada para edição.', 'warning')
        else:
            conn.commit()
            flash('Especialidade atualizada com sucesso.', 'success')
    except Exception:
        conn.rollback()
        flash('Não foi possível atualizar a especialidade. O valor já pode existir no catálogo.', 'warning')
    finally:
        conn.close()

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/especialidade/excluir', methods=['POST'])
@login_required_admin
def excluir_especialidade_admin():
    valor = request.form.get('valor', '').strip().upper()

    if not valor:
        flash('Informe a especialidade para excluir.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        DELETE FROM sugestao_solicitacao
        WHERE tipo = 'especialidade' AND valor = %s
        ''',
        (valor,)
    )
    conn.commit()
    conn.close()

    if c.rowcount > 0:
        flash('Especialidade removida do catálogo.', 'success')
    else:
        flash('Especialidade não encontrada.', 'warning')

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/sistema-insercao/editar', methods=['POST'])
@login_required_admin
def editar_sistema_insercao_admin():
    valor_atual = request.form.get('valor_atual', '').strip().upper()
    valor_novo = request.form.get('valor_novo', '').strip().upper()

    if not valor_atual or not valor_novo:
        flash('Informe o sistema atual e o novo sistema.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    try:
        c.execute(
            '''
            UPDATE sugestao_solicitacao
            SET valor = %s
            WHERE tipo = 'sistema_insercao' AND valor = %s
            ''',
            (valor_novo, valor_atual)
        )
        if c.rowcount == 0:
            flash('Sistema de inserção não encontrado para edição.', 'warning')
        else:
            conn.commit()
            flash('Sistema de inserção atualizado com sucesso.', 'success')
    except Exception:
        conn.rollback()
        flash('Não foi possível atualizar o sistema de inserção. O valor já pode existir no catálogo.', 'warning')
    finally:
        conn.close()

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/sistema-insercao/excluir', methods=['POST'])
@login_required_admin
def excluir_sistema_insercao_admin():
    valor = request.form.get('valor', '').strip().upper()

    if not valor:
        flash('Informe o sistema de inserção para excluir.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        DELETE FROM sugestao_solicitacao
        WHERE tipo = 'sistema_insercao' AND valor = %s
        ''',
        (valor,)
    )
    conn.commit()
    conn.close()

    if c.rowcount > 0:
        flash('Sistema de inserção removido do catálogo.', 'success')
    else:
        flash('Sistema de inserção não encontrada.', 'warning')

    return redirect(url_for('admin_catalogos'))

@app.route('/paciente/<paciente_id>/editar', methods=['GET', 'POST'])
def editar_paciente(paciente_id):
    origem_retorno = normalizar_url_retorno(
        request.form.get('next') or request.args.get('next'),
        fallback=url_for('pacientes')
    )
    paciente_id_resolvido = resolver_id_paciente(paciente_id)
    if not paciente_id_resolvido:
        flash('Paciente não encontrado.', 'warning')
        return redirect(origem_retorno)

    conn = conectar()
    c = conn.cursor()

    if request.method == 'POST':
        cpf_input = request.form.get('cpf', '').strip() if apenas_admin() else ''
        novo_paciente_id = paciente_id_resolvido
        if cpf_input:
            cpf = normalizar_documento(cpf_input)
            if len(cpf) != 11:
                conn.close()
                flash('Informe um CPF com 11 dígitos.', 'warning')
                return redirect(url_for('editar_paciente', paciente_id=paciente_id_resolvido, next=origem_retorno))
            novo_paciente_id = formatar_cpf(cpf)

        nome = request.form.get('nome', '').strip().upper()
        nome_mae_desconhecido = request.form.get('nome_mae_desconhecido') == 'on'
        nome_pai_desconhecido = request.form.get('nome_pai_desconhecido') == 'on'
        nome_mae = 'DESCONHECIDO' if nome_mae_desconhecido else request.form.get('nome_mae', '').strip().upper()
        nome_pai = 'DESCONHECIDO' if nome_pai_desconhecido else request.form.get('nome_pai', '').strip().upper()
        telefone = request.form.get('telefone', '').strip()
        telefone2 = request.form.get('telefone2', '').strip()
        sus = normalizar_documento(request.form.get('sus', '').strip())
        sexo = request.form.get('sexo', '').strip().upper()
        data_obito = normalizar_data_para_iso(request.form.get('data_obito'))
        nascimento = None
        if apenas_admin():
            nascimento_raw = request.form.get('nascimento', '').strip()
            try:
                nascimento = normalizar_data_para_iso(nascimento_raw)
                datetime.strptime(nascimento, '%Y-%m-%d')
            except (TypeError, ValueError):
                conn.close()
                flash('Informe uma data de nascimento válida.', 'warning')
                return redirect(url_for('editar_paciente', paciente_id=paciente_id_resolvido, next=origem_retorno))
        oncologico = request.form.get('oncologico') == 'on'
        hipertensao = request.form.get('hipertensao') == 'on'
        diabetes = request.form.get('diabetes') == 'on'
        rua = request.form.get('rua', '').strip().upper()
        numero = request.form.get('numero', '').strip().upper()
        bairro = request.form.get('bairro', '').strip().strip().upper()
        sem_numero = request.form.get('sem_numero') == 'on'
        endereco = montar_endereco(rua, numero, bairro, sem_numero=sem_numero)

        if not nome:
            conn.close()
            flash('O nome do paciente é obrigatório.', 'warning')
            return redirect(url_for('editar_paciente', paciente_id=paciente_id_resolvido, next=origem_retorno))
        if not nome_mae or not nome_pai:
            conn.close()
            flash('Informe o nome da mãe e o nome do pai ou marque a opção de desconhecido.', 'warning')
            return redirect(url_for('editar_paciente', paciente_id=paciente_id_resolvido, next=origem_retorno))
        if sexo not in ('FEMININO', 'MASCULINO', 'OUTRO'):
            conn.close()
            flash('Selecione uma opção válida para o sexo do paciente.', 'warning')
            return redirect(url_for('editar_paciente', paciente_id=paciente_id_resolvido, next=origem_retorno))

        if novo_paciente_id != paciente_id_resolvido:
            c.execute(
                'SELECT id FROM paciente WHERE id = %s AND id <> %s LIMIT 1',
                (novo_paciente_id, paciente_id_resolvido)
            )
            if c.fetchone():
                conn.close()
                flash('Já existe um paciente cadastrado com este CPF.', 'warning')
                return redirect(url_for('editar_paciente', paciente_id=paciente_id_resolvido, next=origem_retorno))

            c.execute(
                'UPDATE paciente SET id = %s WHERE id = %s',
                (novo_paciente_id, paciente_id_resolvido)
            )

        if apenas_admin():
            c.execute(
                'UPDATE paciente SET nome = %s, nome_mae = %s, nome_pai = %s, telefone = %s, telefone2 = %s, sus = %s, data_obito = %s, oncologico = %s, sexo = %s, hipertensao = %s, diabetes = %s, endereco = %s, nascimento = %s WHERE id = %s',
                (nome, nome_mae or None, nome_pai or None, telefone, telefone2 or None, sus if sus else None, data_obito, oncologico, sexo, hipertensao, diabetes, endereco, nascimento, novo_paciente_id)
            )
        else:
            c.execute(
                'UPDATE paciente SET nome = %s, nome_mae = %s, nome_pai = %s, telefone = %s, telefone2 = %s, sus = %s, data_obito = %s, oncologico = %s, sexo = %s, hipertensao = %s, diabetes = %s, endereco = %s WHERE id = %s',
                (nome, nome_mae or None, nome_pai or None, telefone, telefone2 or None, sus if sus else None, data_obito, oncologico, sexo, hipertensao, diabetes, endereco, paciente_id_resolvido)
            )

        if data_obito:
            c.execute(
                '''
                UPDATE solicitacao
                SET conclusao = 'OBITO'
                WHERE paciente_id = %s
                                    AND TRIM(COALESCE(data_realizacao, '')) = ''
                  AND TRIM(COALESCE(conclusao, '')) = ''
                ''',
                (novo_paciente_id,)
            )

        conn.commit()
        conn.close()

        if novo_paciente_id != paciente_id_resolvido:
            caminho_paciente_antigo = f'/paciente/{paciente_id_resolvido}'
            parsed_origem = urlparse(origem_retorno)
            if parsed_origem.path.startswith(caminho_paciente_antigo + '/'):
                caminho_atualizado = parsed_origem.path.replace(
                    caminho_paciente_antigo,
                    f'/paciente/{novo_paciente_id}',
                    1,
                )
                origem_retorno = urlunparse(parsed_origem._replace(path=caminho_atualizado))

        flash('Paciente atualizado com sucesso!', 'success')
        return redirect(origem_retorno)

    c.execute(
        'SELECT id, nome, nascimento, telefone, endereco, sus, data_obito, oncologico, nome_mae, telefone2, nome_pai, sexo, hipertensao, diabetes FROM paciente WHERE id = %s',
        (paciente_id_resolvido,)
    )
    paciente = c.fetchone()
    conn.close()

    if not paciente:
        flash('Paciente não encontrado.', 'warning')
        return redirect(origem_retorno)

    endereco_campos = separar_endereco_em_campos(paciente[4])
    cpf_paciente = formatar_cpf(paciente[0]) if eh_cpf(paciente[0]) else ''
    return render_template(
        'editar_paciente.html',
        paciente=paciente,
        cpf_paciente=cpf_paciente,
        endereco_campos=endereco_campos,
        origem_retorno=origem_retorno,
    )

@app.route('/paciente/<paciente_id>/visualizar')
def visualizar_paciente(paciente_id):
    paciente_id_resolvido = resolver_id_paciente(paciente_id)
    if not paciente_id_resolvido:
        flash('Paciente não encontrado.', 'warning')
        return redirect(url_for('pacientes'))

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT id, nome, nascimento, sexo, telefone, telefone2, sus, endereco,
               nome_mae, nome_pai, oncologico, hipertensao, diabetes, data_obito
        FROM paciente
        WHERE id = %s
        ''',
        (paciente_id_resolvido,)
    )
    paciente = c.fetchone()
    conn.close()

    if not paciente:
        flash('Paciente não encontrado.', 'warning')
        return redirect(url_for('pacientes'))

    origem_retorno = normalizar_url_retorno(
        request.args.get('next'),
        fallback=url_for('pacientes')
    )
    return render_template(
        'visualizar_paciente.html',
        paciente=paciente,
        idade_paciente=calcular_idade(paciente[2]),
        origem_retorno=origem_retorno,
    )

@app.route('/paciente/<paciente_id>')
def historico_paciente(paciente_id):
    paciente_id_resolvido = resolver_id_paciente(paciente_id)
    if not paciente_id_resolvido:
        flash('Paciente não encontrado.', 'warning')
        return redirect(url_for('pacientes'))

    conn = conectar()
    c = conn.cursor()
    c.execute('SELECT id, nome, nascimento FROM paciente WHERE id = %s', (paciente_id_resolvido,))
    paciente = c.fetchone()
    c.execute(
        '''
        SELECT
            MIN(id) AS id,
            data_solicitacao,
            data_entrada,
            tipo,
            especialidade,
            prioridade,
            status,
            data_realizacao,
            unidade_realizadora,
            conclusao,
            financiamento,
            COUNT(*) FILTER (WHERE UPPER(COALESCE(conclusao, '')) NOT IN ('CANCELADO', 'OBITO')) AS quantidade_solicitacoes
        FROM solicitacao
        WHERE paciente_id = %s
        GROUP BY data_solicitacao, data_entrada, tipo, especialidade, prioridade, status, data_realizacao, unidade_realizadora, conclusao, financiamento
        ORDER BY data_entrada DESC, status ASC
        ''',
        (paciente_id_resolvido,)
    )
    historico = [h for h in c.fetchall() if especialidade_permitida(h[4])]
    conn.close()
    origem_retorno = normalizar_url_retorno(request.args.get('next'), fallback=url_for('solicitacoes'))
    idade_paciente = calcular_idade(paciente[2] if paciente and len(paciente) > 2 else None)

    return render_template(
        'historico_paciente.html',
        paciente_id=paciente_id_resolvido,
        paciente=paciente,
        historico=historico,
        origem_retorno=origem_retorno,
        idade_paciente=idade_paciente,
    )

def gerar_pdf_ficha_solicitacao(solicitacao):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=0.55 * inch,
        leftMargin=0.55 * inch,
        topMargin=0.55 * inch,
        bottomMargin=0.55 * inch,
    )
    styles = getSampleStyleSheet()
    estilo_cabecalho = ParagraphStyle(
        'FichaSolicitacaoCabecalho',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=13,
        leading=17,
        textColor=colors.white,
        alignment=TA_LEFT,
    )
    estilo_titulo = ParagraphStyle(
        'FichaSolicitacaoTitulo',
        parent=styles['Title'],
        fontName='Helvetica-Bold',
        fontSize=16,
        leading=20,
        textColor=colors.HexColor('#164477'),
        alignment=TA_LEFT,
        spaceAfter=8,
    )
    estilo_secao = ParagraphStyle(
        'FichaSolicitacaoSecao',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=10,
        leading=13,
        textColor=colors.HexColor('#164477'),
    )
    estilo_rotulo = ParagraphStyle(
        'FichaSolicitacaoRotulo',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=11,
        textColor=colors.HexColor('#475569'),
    )
    estilo_valor = ParagraphStyle(
        'FichaSolicitacaoValor',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        leading=12,
        textColor=colors.HexColor('#1f2937'),
    )

    def paragrafo(valor, estilo):
        texto = '-' if valor is None or not str(valor).strip() else str(valor).strip()
        return Paragraph(escape(texto).replace('\r\n', '\n').replace('\n', '<br/>'), estilo)

    caminho_logo = os.path.join(app.root_path, 'static', 'image_7426c3df.png')
    if os.path.exists(caminho_logo):
        cabecalho = Table(
            [[ReportLabImage(caminho_logo, width=0.48 * inch, height=0.48 * inch),
              Paragraph('SIGA SAÚDE<br/>Secretaria Municipal de Saúde de Fernando Pedroza', estilo_cabecalho)]],
            colWidths=[0.7 * inch, doc.width - 0.7 * inch],
        )
    else:
        cabecalho = Table(
            [[Paragraph('SIGA SAÚDE<br/>Secretaria Municipal de Saúde de Fernando Pedroza', estilo_cabecalho)]],
            colWidths=[doc.width],
        )
    cabecalho.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#0d6efd')),
        ('VALIGN', (0, 0), (-1, -1), 'MIDDLE'),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('LEFTPADDING', (0, 0), (-1, -1), 10),
        ('RIGHTPADDING', (0, 0), (-1, -1), 10),
        ('TOPPADDING', (0, 0), (-1, -1), 9),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 9),
    ]))

    dados = solicitacao
    story = [
        cabecalho,
        Spacer(1, 0.2 * inch),
        Paragraph(f'Ficha da Solicitação #{dados["id"]}', estilo_titulo),
    ]

    secoes = [
        ('Identificação do paciente', [
            ('Nome', dados['paciente_nome']),
            ('CPF / Identificação', formatar_identificador_paciente(dados['paciente_id'])),
            ('Cartão SUS', formatar_sus(dados['paciente_sus'])),
            ('Nascimento', formatar_data_br(dados['paciente_nascimento'])),
            ('Sexo', dados['paciente_sexo']),
        ]),
        ('Dados da solicitação', [
            ('Data da solicitação', formatar_data_br(dados['data_solicitacao'])),
            ('Data de entrada', formatar_data_br(dados['data_entrada'])),
            ('Data de cadastro', formatar_data_br(dados['data_insercao'])),
            ('Profissional solicitante', dados['profissional_solicitante']),
            ('Ocupação / Conselho', dados['ocupacao']),
            ('Unidade solicitante', dados['unidade_solicitante']),
            ('Tipo de requisição', dados['tipo']),
            ('Especialidade / Descrição', dados['especialidade']),
            ('Quantidade no grupo', dados['quantidade_solicitacoes']),
            ('Descrição complementar', dados['descricao']),
            ('CID', dados['cid']),
            ('Prioridade', {'SIM': 'Sim', 'NAO': 'Não', 'NÃO': 'Não'}.get((dados['prioridade'] or '').upper(), dados['prioridade'])),
            ('Status', dados['status']),
            ('Previsão de retorno', formatar_data_br(dados['data_retorno'])),
            ('Sistema de inserção', dados['sistema_insercao']),
            ('Encaminhamento', dados['encaminhamento']),
        ]),
        ('Resumo clínico', [
            ('Informações clínicas', dados['resumo_clinico']),
        ]),
        ('Acompanhamento', [
            ('Data de realização', formatar_data_br(dados['data_realizacao'])),
            ('Unidade realizadora', dados['unidade_realizadora']),
            ('Conclusão', dados['conclusao']),
            ('Financiamento', {'CONVENIO': 'Recursos próprios'}.get((dados['financiamento'] or '').upper(), dados['financiamento'])),
        ]),
    ]

    for titulo, campos in secoes:
        linhas = [[Paragraph(titulo, estilo_secao), '']]
        linhas.extend([
            [Paragraph(rotulo, estilo_rotulo), paragrafo(valor, estilo_valor)]
            for rotulo, valor in campos
        ])
        tabela = Table(
            linhas,
            colWidths=[1.65 * inch, doc.width - 1.65 * inch],
            repeatRows=1,
            splitInRow=1,
        )
        tabela.setStyle(TableStyle([
            ('SPAN', (0, 0), (-1, 0)),
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#e8f1ff')),
            ('BACKGROUND', (0, 1), (0, -1), colors.HexColor('#f8fafc')),
            ('GRID', (0, 1), (-1, -1), 0.35, colors.HexColor('#d1d5db')),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
            ('RIGHTPADDING', (0, 0), (-1, -1), 8),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ]))
        story.extend([tabela, Spacer(1, 0.12 * inch)])

    story.append(Paragraph(
        f'Documento gerado em {datetime.now().strftime("%d/%m/%Y %H:%M")}.',
        styles['Italic'],
    ))

    def desenhar_rodape(canvas, documento):
        criador_nome = (dados.get('criador_nome') or '').strip()
        criador_id = dados.get('criador_usuario_id')
        if criador_nome and criador_id:
            texto_criador = f'Criado por: {criador_nome} (ID {criador_id})'
        elif criador_nome:
            texto_criador = f'Criado por: {criador_nome}'
        elif criador_id:
            texto_criador = f'Criado por: Usuário ID {criador_id}'
        else:
            texto_criador = 'Criador: Não registrado'

        canvas.saveState()
        canvas.setFont('Helvetica', 8)
        canvas.setFillColor(colors.HexColor('#64748b'))
        canvas.drawRightString(
            documento.pagesize[0] - documento.rightMargin,
            0.3 * inch,
            texto_criador,
        )
        canvas.restoreState()

    doc.build(story, onFirstPage=desenhar_rodape, onLaterPages=desenhar_rodape)
    return buffer.getvalue()

@app.route('/solicitacao/<int:solicitacao_id>/visualizar')
def visualizar_solicitacao_pdf(solicitacao_id):
    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT
            s.id,
            s.paciente_id,
            p.nome,
            p.nascimento,
            p.sus,
            p.sexo,
            s.data_solicitacao,
            s.data_entrada,
            s.data_insercao,
            s.profissional_solicitante,
            s.ocupacao,
            s.unidade_solicitante,
            s.tipo,
            s.especialidade,
            s.descricao,
            s.resumo_clinico,
            s.prioridade,
            s.status,
            s.data_retorno,
            s.cid,
            s.sistema_insercao,
            s.encaminhamento,
            s.data_realizacao,
            s.unidade_realizadora,
            s.conclusao,
            s.financiamento,
            (
                SELECT COUNT(*)
                FROM solicitacao s2
                WHERE s2.paciente_id = s.paciente_id
                    AND s2.data_solicitacao IS NOT DISTINCT FROM s.data_solicitacao
                    AND s2.data_entrada IS NOT DISTINCT FROM s.data_entrada
                    AND s2.tipo IS NOT DISTINCT FROM s.tipo
                    AND s2.especialidade IS NOT DISTINCT FROM s.especialidade
                    AND s2.prioridade IS NOT DISTINCT FROM s.prioridade
                    AND s2.status IS NOT DISTINCT FROM s.status
                    AND s2.data_realizacao IS NOT DISTINCT FROM s.data_realizacao
                    AND s2.unidade_realizadora IS NOT DISTINCT FROM s.unidade_realizadora
                    AND s2.conclusao IS NOT DISTINCT FROM s.conclusao
                    AND s2.financiamento IS NOT DISTINCT FROM s.financiamento
                    ) AS quantidade_solicitacoes,
                    s.criador_usuario_id,
                    s.criador_nome
        FROM solicitacao s
        INNER JOIN paciente p ON p.id = s.paciente_id
        WHERE s.id = %s
        ''',
        (solicitacao_id,)
    )
    linha = c.fetchone()
    conn.close()

    if not linha:
        flash('Solicitação não encontrada.', 'warning')
        return redirect(url_for('solicitacoes'))

    nomes_campos = (
        'id', 'paciente_id', 'paciente_nome', 'paciente_nascimento', 'paciente_sus',
        'paciente_sexo', 'data_solicitacao', 'data_entrada', 'data_insercao',
        'profissional_solicitante', 'ocupacao', 'unidade_solicitante', 'tipo',
        'especialidade', 'descricao', 'resumo_clinico', 'prioridade', 'status',
        'data_retorno', 'cid', 'sistema_insercao', 'encaminhamento',
        'data_realizacao', 'unidade_realizadora', 'conclusao', 'financiamento',
        'quantidade_solicitacoes', 'criador_usuario_id', 'criador_nome',
    )
    dados = dict(zip(nomes_campos, linha))
    if not especialidade_permitida(dados['especialidade']):
        flash('Seu perfil não tem acesso a esta solicitação.', 'warning')
        return redirect(url_for('historico_paciente', paciente_id=dados['paciente_id']))

    conteudo_pdf = gerar_pdf_ficha_solicitacao(dados)
    return Response(
        conteudo_pdf,
        mimetype='application/pdf',
        headers={
            'Content-Disposition': f'inline; filename="solicitacao_{solicitacao_id}.pdf"',
            'Cache-Control': 'private, no-store',
        },
    )

@app.route('/solicitacao/<int:solicitacao_id>/termo-retirada')
def termo_retirada_solicitacao(solicitacao_id):
    data_retirada_raw = request.args.get('data_retirada', '').strip()
    data_retirada = normalizar_data_para_iso(data_retirada_raw) if data_retirada_raw else datetime.now().strftime('%Y-%m-%d')

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT
            s.id,
            s.paciente_id,
            p.nome,
            s.especialidade,
            s.data_entrada
        FROM solicitacao s
        INNER JOIN paciente p ON p.id = s.paciente_id
        WHERE s.id = %s
        ''',
        (solicitacao_id,)
    )
    solicitacao = c.fetchone()
    conn.close()

    if not solicitacao:
        flash('Solicitação não encontrada para gerar o termo de retirada.', 'warning')
        return redirect(url_for('solicitacoes'))

    pdf_content = gerar_pdf_termo_retirada_solicitacao(
        paciente_nome=solicitacao[2],
        paciente_id=solicitacao[1],
        especialidade=solicitacao[3],
        data_entrada=solicitacao[4],
        data_retirada=data_retirada,
        solicitacao_id=solicitacao[0],
    )

    nome_arquivo = f"termo_retirada_{solicitacao[0]}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
    return Response(
        pdf_content,
        mimetype='application/pdf',
        headers={
            'Content-Disposition': f'attachment; filename={nome_arquivo}'
        }
    )

@app.route('/solicitacao/<int:solicitacao_id>/editar', methods=['GET', 'POST'])
def editar_solicitacao(solicitacao_id):
    conn = conectar()
    c = conn.cursor()
    origem_retorno = normalizar_url_retorno(request.form.get('next') or request.args.get('next'), fallback=None)

    c.execute(
        '''
        SELECT paciente_id, conclusao
        FROM solicitacao
        WHERE id = %s
        ''',
        (solicitacao_id,)
    )
    solicitacao_atual = c.fetchone()
    if solicitacao_atual and not especialidade_permitida(especialidade_da_solicitacao(c, solicitacao_id)):
        conn.close()
        flash('Seu perfil não tem acesso a esta solicitação.', 'warning')
        return redirect(url_for('solicitacoes'))
    if solicitacao_atual and (solicitacao_atual[1] or '').upper() == 'OBITO':
        conn.close()
        flash('Solicitações com conclusão de óbito não podem ser editadas.', 'warning')
        return redirect(url_for('historico_paciente', paciente_id=solicitacao_atual[0]))

    if request.method == 'POST':
        paciente_id = request.form.get('paciente_id', '').strip()
        data_realizacao = normalizar_data_para_iso(request.form.get('data_realizacao'))
        unidade_realizadora = request.form.get('unidade_realizadora', '').strip().upper()
        financiamento = request.form.get('financiamento', '').strip().upper()
        conclusao = request.form.get('conclusao', '').strip().upper()

        opcoes_conclusao = {'PRESENTE', 'AUSENTE', 'CANCELADO', 'RETIRADO', 'DUPLICADA', 'OBITO'}
        conclusao = conclusao if conclusao in opcoes_conclusao else None
        opcoes_financiamento = {'SUS', 'CONVENIO'}
        financiamento = financiamento if financiamento in opcoes_financiamento else None

        # Se a conclusão for CANCELADO, RETIRADO ou OBITO, limpar o financiamento (não deve ser exigido)
        if conclusao in ('CANCELADO', 'RETIRADO', 'OBITO'):
            financiamento = None

        # Buscar dados da solicitação original
        c.execute(
            '''
            SELECT paciente_id, data_solicitacao, tipo, especialidade
            FROM solicitacao
            WHERE id = %s
            ''',
            (solicitacao_id,)
        )
        solicitacao_info = c.fetchone()
        
        if solicitacao_info:
            orig_paciente_id, data_solicitacao, tipo, especialidade = solicitacao_info

            # Verificar se existe outra solicitação com os mesmos dados (duplicada)
            c.execute(
                '''
                SELECT id
                FROM solicitacao
                WHERE paciente_id = %s AND data_solicitacao = %s AND tipo = %s AND especialidade = %s AND id <> %s
                LIMIT 1
                ''',
                (orig_paciente_id, data_solicitacao, tipo, especialidade, solicitacao_id)
            )
            registro_duplicado = c.fetchone()

            if conclusao == 'DUPLICADA' or (conclusao == 'CANCELADO' and registro_duplicado):
                # Se marcar como DUPLICADA ou CANCELADO com duplicata encontrada:
                # Excluir apenas o registro atual, deixando a outra solicitação intacta
                c.execute('DELETE FROM solicitacao WHERE id = %s', (solicitacao_id,))
            else:
                # Para outros status ou CANCELADO sem duplicata:
                # Aplicar a mesma ação para todas as solicitações do mesmo paciente 
                # com a mesma especialidade, mesmo tipo e mesma data de solicitação
                c.execute(
                    '''
                    UPDATE solicitacao 
                    SET data_realizacao = %s, unidade_realizadora = %s, conclusao = %s, financiamento = %s 
                    WHERE paciente_id = %s AND data_solicitacao = %s AND tipo = %s AND especialidade = %s
                    ''',
                    (
                        data_realizacao if data_realizacao else None,
                        unidade_realizadora if unidade_realizadora else None,
                        conclusao,
                        financiamento,
                        orig_paciente_id,
                        data_solicitacao,
                        tipo,
                        especialidade
                    )
                )
        
        conn.commit()

        if solicitacao_info:
            paciente_id = solicitacao_info[0]
        elif not paciente_id:
            c.execute('SELECT paciente_id FROM solicitacao WHERE id = %s', (solicitacao_id,))
            linha = c.fetchone()
            paciente_id = linha[0] if linha else ''

        conn.close()
        if not solicitacao_info and paciente_id:
            paciente_id = resolver_id_paciente(paciente_id) or paciente_id
        if origem_retorno:
            return redirect(origem_retorno)
        if paciente_id:
            return redirect(url_for('historico_paciente', paciente_id=paciente_id))
        return redirect(url_for('solicitacoes'))

    c.execute(
        '''
        SELECT id, paciente_id, data_solicitacao, data_entrada, tipo, especialidade, prioridade, status, data_realizacao, unidade_realizadora, conclusao, financiamento, criador_nome, criador_usuario_id
        FROM solicitacao
        WHERE id = %s
        ''',
        (solicitacao_id,)
    )
    solicitacao = c.fetchone()
    conn.close()

    if not solicitacao:
        return redirect(url_for('solicitacoes'))

    if (solicitacao[10] or '').upper() == 'OBITO':
        flash('Solicitações com conclusão de óbito não podem ser editadas.', 'warning')
        return redirect(url_for('historico_paciente', paciente_id=solicitacao[1]))

    paciente_id = resolver_id_paciente(request.args.get('paciente_id', solicitacao[1])) or solicitacao[1]
    if not request.args.get('next'):
        origem_retorno = url_for('historico_paciente', paciente_id=paciente_id)
    return render_template(
        'editar_solicitacao.html',
        solicitacao=solicitacao,
        paciente_id=paciente_id,
        origem_retorno=origem_retorno,
    )

@app.route('/solicitacao/<int:solicitacao_id>/editar-dados', methods=['GET', 'POST'])
def editar_dados_solicitacao(solicitacao_id):
    conn = conectar()
    c = conn.cursor()
    origem_retorno = normalizar_url_retorno(request.form.get('next') or request.args.get('next'), fallback=None)

    # Buscar dados da solicitação
    c.execute(
        '''
        SELECT id, paciente_id, data_solicitacao, data_entrada, prioridade, status, resumo_clinico,
               conclusao, profissional_solicitante, ocupacao, unidade_solicitante,
               criador_nome, criador_usuario_id
        FROM solicitacao
        WHERE id = %s
        ''',
        (solicitacao_id,)
    )
    solicitacao = c.fetchone()

    if not solicitacao:
        conn.close()
        flash('Solicitação não encontrada.', 'warning')
        return redirect(url_for('solicitacoes'))

    if not especialidade_permitida(especialidade_da_solicitacao(c, solicitacao_id)):
        conn.close()
        flash('Seu perfil não tem acesso a esta solicitação.', 'warning')
        return redirect(url_for('solicitacoes'))

    solicitacao_concluida = bool((solicitacao[7] or '').strip())
    profissionais_solicitantes = []
    if request.method == 'POST' and not solicitacao_concluida:
        profissionais_solicitantes = listar_catalogo_solicitante('profissional_solicitante')

    if request.method == 'POST':
        prioridade = request.form.get('prioridade', '').strip()
        status = request.form.get('status', '').strip().upper()
        resumo_clinico = request.form.get('resumo_clinico', '').strip()

        # Validar resumo clínico - obrigatório
        if not resumo_clinico:
            conn.close()
            flash('O campo "Resumo Clínico" é obrigatório. Por favor, preencha antes de salvar.', 'warning')
            paciente_id = solicitacao[1]
            return redirect(url_for('editar_dados_solicitacao', solicitacao_id=solicitacao_id, paciente_id=paciente_id, next=request.form.get('next', '')))

        # Validar prioridade (mantém case original)
        opcoes_prioridade = {'SIM', 'NÃO'}
        prioridade = prioridade if prioridade in opcoes_prioridade else None

        # Validar status
        opcoes_status = {'ELETIVO', 'URGENTE', 'RETORNO'}
        status = status if status in opcoes_status else None

        # Solicitante só pode ser alterado enquanto a solicitação não está concluída
        if solicitacao_concluida:
            profissional_solicitante, ocupacao, unidade_solicitante = solicitacao[8], solicitacao[9], solicitacao[10]
        else:
            profissional_solicitante = request.form.get('profissional_solicitante', '').strip() or None
            unidade_solicitante = request.form.get('unidade_solicitante', '').strip() or None
            profissional_catalogo = next(
                (i for i in profissionais_solicitantes
                 if i['valor'].upper() == (profissional_solicitante or '').upper()),
                None
            )
            # Atualiza os dados profissionais a partir do catálogo ao editar solicitações antigas.
            ocupacao = formatar_ocupacao_profissional(profissional_catalogo) or None
            if profissional_solicitante and not profissional_catalogo:
                mesmo_profissional = (solicitacao[8] or '').upper() == profissional_solicitante.upper()
                if mesmo_profissional:
                    ocupacao = solicitacao[9]

        # Atualizar apenas a solicitação específica
        c.execute(
            '''
            UPDATE solicitacao 
            SET prioridade = %s, status = %s, resumo_clinico = %s,
                profissional_solicitante = %s, ocupacao = %s, unidade_solicitante = %s
            WHERE id = %s
            ''',
            (
                prioridade,
                status,
                resumo_clinico,
                profissional_solicitante,
                ocupacao,
                unidade_solicitante,
                solicitacao_id
            )
        )
        
        conn.commit()
        conn.close()

        paciente_id = solicitacao[1]
        if origem_retorno:
            return redirect(origem_retorno)
        return redirect(url_for('historico_paciente', paciente_id=paciente_id))

    conn.close()

    profissionais_solicitantes = listar_catalogo_solicitante('profissional_solicitante')
    paciente_id = resolver_id_paciente(request.args.get('paciente_id', solicitacao[1])) or solicitacao[1]
    if not request.args.get('next'):
        origem_retorno = url_for('historico_paciente', paciente_id=paciente_id)

    return render_template(
        'editar_dados_solicitacao.html',
        solicitacao=solicitacao,
        paciente_id=paciente_id,
        origem_retorno=origem_retorno,
        solicitacao_concluida=solicitacao_concluida,
        profissionais_solicitantes=profissionais_solicitantes,
        unidades_solicitantes=listar_catalogo_solicitante('unidade_solicitante'),
    )

@app.route('/solicitacoes')
def solicitacoes():
    origem_retorno = normalizar_url_retorno(request.args.get('next'), fallback=url_for('index'))
    pagina = request.args.get('pagina', 1, type=int) or 1
    cpf = request.args.get('cpf', '').strip()
    sus = request.args.get('sus', '').strip()
    especialidade = request.args.get('especialidade', '').strip()
    prioridade = request.args.get('prioridade', '').strip()
    status = request.args.get('status', '').strip()
    lista_solicitacoes, modo_urgencia_em_espera, mostrar_tipos_radiografia, total_retorno_agendado, retorno_agendado_registros = consultar_solicitacoes(cpf, sus, especialidade, prioridade, status)
    paginacao = paginar_registros(lista_solicitacoes, pagina)

    return render_template('solicitacoes.html', solicitacoes=paginacao['registros'],
        cpf=cpf, sus=sus, especialidade=especialidade, prioridade=prioridade, status=status,
        origem_retorno=origem_retorno,
        total_retorno_agendado=total_retorno_agendado,
        retorno_agendado_registros=retorno_agendado_registros,
        modo_urgencia_em_espera=modo_urgencia_em_espera, mostrar_filtros=False,
        mostrar_tipos_radiografia=mostrar_tipos_radiografia,
        pagina_atual=paginacao['pagina_atual'], total_paginas=paginacao['total_paginas'],
        total_registros=paginacao['total_registros'], itens_por_pagina=paginacao['itens_por_pagina'],
        inicio_exibicao=paginacao['inicio_exibicao'], fim_exibicao=paginacao['fim_exibicao'],
        paginas_visiveis=paginacao['paginas_visiveis'], rota_paginacao='solicitacoes')

@app.route('/pesquisar')
def pesquisar():
    origem_retorno = normalizar_url_retorno(request.args.get('next'), fallback=url_for('index'))
    pagina = request.args.get('pagina', 1, type=int) or 1
    cpf = request.args.get('cpf', '').strip()
    sus = request.args.get('sus', '').strip()
    especialidade = request.args.get('especialidade', '').strip()
    prioridade = request.args.get('prioridade', '').strip()
    status = request.args.get('status', '').strip()

    lista_solicitacoes, modo_urgencia_em_espera, mostrar_tipos_radiografia, total_retorno_agendado, retorno_agendado_registros = consultar_solicitacoes(cpf, sus, especialidade, prioridade, status)
    paginacao = paginar_registros(lista_solicitacoes, pagina)

    return render_template('solicitacoes.html', solicitacoes=paginacao['registros'],
        cpf=cpf, sus=sus, especialidade=especialidade, prioridade=prioridade, status=status,
        origem_retorno=origem_retorno,
        total_retorno_agendado=total_retorno_agendado,
        retorno_agendado_registros=retorno_agendado_registros,
        modo_urgencia_em_espera=modo_urgencia_em_espera, mostrar_filtros=True,
        mostrar_tipos_radiografia=mostrar_tipos_radiografia,
        pagina_atual=paginacao['pagina_atual'], total_paginas=paginacao['total_paginas'],
        total_registros=paginacao['total_registros'], itens_por_pagina=paginacao['itens_por_pagina'],
        inicio_exibicao=paginacao['inicio_exibicao'], fim_exibicao=paginacao['fim_exibicao'],
        paginas_visiveis=paginacao['paginas_visiveis'], rota_paginacao='pesquisar')

@app.route('/relatorios/gerar_texto_pdf', methods=['POST'])
def gerar_pdf_relatorio_texto_route():
    dados = request.get_json(silent=True) or {}
    conteudo = dados.get('conteudo', '')
    titulo = dados.get('titulo', 'Relatório')
    periodo = dados.get('periodo', 'Todos os registros')
    tipo = dados.get('tipo', 'Sintético')

    pdf_content = gerar_pdf_relatorio_texto(conteudo, titulo, periodo, tipo=tipo)
    nome_arquivo = f"relatorio_texto_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
    return Response(
        pdf_content,
        mimetype='application/pdf',
        headers={'Content-Disposition': f'attachment; filename={nome_arquivo}'}
    )

def listar_profissionais_relatorio(especialidade='', situacao='REALIZADOS', tipo='', sexo='', financiamento='', data_inicio='', data_fim=''):
    conn = conectar()
    c = conn.cursor()
    query = '''
        SELECT DISTINCT TRIM(s.profissional_solicitante) AS profissional
        FROM solicitacao s
        LEFT JOIN paciente p ON p.id = s.paciente_id
        WHERE TRIM(COALESCE(s.profissional_solicitante, '')) <> ''
          AND UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
          AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
    '''
    params = []

    if situacao == 'RETIRADOS':
        query += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
    elif situacao == 'EM_ESPERA':
        query += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
    else:
        query += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
        query += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

    if especialidade:
        query += (
            " AND translate(UPPER(COALESCE(s.especialidade, '')), "
            "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
            "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
        )
        params.append(f"%{normalizar_texto_busca(especialidade)}%")
    if tipo in tipos_relatorio_ativos():
        query += ' AND UPPER(s.tipo) = %s'
        params.append(tipo)
    if sexo:
        query += " AND UPPER(COALESCE(p.sexo, '')) = %s"
        params.append(sexo)
    if financiamento:
        query += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
        params.append(financiamento)
    if data_inicio:
        campo_data = 's.data_entrada' if situacao == 'EM_ESPERA' else 's.data_realizacao'
        query += f' AND {campo_data} >= %s'
        params.append(data_inicio)
    if data_fim:
        campo_data = 's.data_entrada' if situacao == 'EM_ESPERA' else 's.data_realizacao'
        query += f' AND {campo_data} <= %s'
        params.append(data_fim)

    query += ' ORDER BY profissional'
    c.execute(query, params)
    profissionais = [r[0] for r in c.fetchall() if r and r[0]]
    conn.close()
    return profissionais


@app.route('/api/relatorios/profissionais')
def api_profissionais_relatorio():
    if not usuario_logado():
        return jsonify([]), 401

    situacao = request.args.get('situacao', 'REALIZADOS').strip().upper()
    if situacao not in ('REALIZADOS', 'EM_ESPERA', 'RETIRADOS'):
        situacao = 'REALIZADOS'
    tipo = request.args.get('tipo', '').strip().upper()
    if tipo not in tipos_relatorio_ativos():
        tipo = ''
    sexo = request.args.get('sexo', '').strip().upper()
    if sexo not in ('FEMININO', 'MASCULINO', 'OUTRO'):
        sexo = ''
    financiamento = request.args.get('financiamento', '').strip().upper()
    if financiamento not in ('SUS', 'CONVENIO'):
        financiamento = ''

    data_inicio_raw = request.args.get('data_inicio', '').strip()
    data_fim_raw = request.args.get('data_fim', '').strip()
    data_inicio = normalizar_data_para_iso(data_inicio_raw) if data_inicio_raw else ''
    data_fim = normalizar_data_para_iso(data_fim_raw) if data_fim_raw else ''

    profissionais = listar_profissionais_relatorio(
        especialidade=request.args.get('especialidade', '').strip(),
        situacao=situacao,
        tipo=tipo,
        sexo=sexo,
        financiamento=financiamento,
        data_inicio=data_inicio,
        data_fim=data_fim,
    )
    return jsonify(profissionais)


@app.route('/relatorios')
def relatorios():
    tipo = request.args.get('tipo', '').strip().upper()
    if tipo not in tipos_relatorio_ativos() and tipo != '':
        tipo = ''
    especialidade = request.args.get('especialidade', '').strip()
    grupo_exame = request.args.get('grupo_exame', '').strip().upper()
    if grupo_exame not in GRUPOS_EXAMES_RELATORIO:
        grupo_exame = ''
    detalhar_especialidade = _normalizar_texto_procedimento(
        request.args.get('detalhar_especialidade', '')
    )
    especialidade_relatorio = especialidade
    if grupo_exame:
        nome_grupo_exame = GRUPOS_EXAMES_RELATORIO[grupo_exame]
        especialidade_relatorio = (
            f'{especialidade} - {nome_grupo_exame}' if especialidade else nome_grupo_exame
        )
    sexo = request.args.get('sexo', '').strip().upper()
    if sexo not in ('FEMININO', 'MASCULINO', 'OUTRO'):
        sexo = ''
    paciente = request.args.get('paciente', '').strip()
    profissional = request.args.get('profissional', '').strip()
    situacao = request.args.get('situacao', 'REALIZADOS').strip().upper()
    data_inicio_raw = request.args.get('data_inicio', '').strip()
    data_fim_raw = request.args.get('data_fim', '').strip()
    formato = request.args.get('formato', 'html').strip().lower()
    view = request.args.get('view', 'resumo').strip().lower()
    acao = request.args.get('acao', '').strip().lower()
    ordenacao = request.args.get('ordenacao', 'nome_asc').strip().lower()

    if situacao not in ('REALIZADOS', 'EM_ESPERA', 'RETIRADOS'):
        situacao = 'REALIZADOS'
    if acao == 'paciente':
        view = 'paciente'
    if view not in ('resumo', 'pacientes_mais_solicitacoes', 'especialidades_maior_espera', 'ia', 'paciente', 'financiamento_nao_informado', 'sexo_detalhado', 'profissionais_solicitantes'):
        view = 'resumo'
    if ordenacao not in ('nome_asc', 'nome_desc', 'data_asc', 'data_desc', 'idade_desc', 'idade_asc'):
        ordenacao = 'nome_asc'

    data_inicio = normalizar_data_para_iso(data_inicio_raw) if data_inicio_raw else ''
    data_fim = normalizar_data_para_iso(data_fim_raw) if data_fim_raw else ''
    financiamento = request.args.get('financiamento', '').strip().upper()
    financiamento = financiamento if financiamento in ('SUS', 'CONVENIO') else ''
    tempo_espera = request.args.get('tempo_espera', '').strip() == '1'
    pergunta_ia = request.args.get('pergunta_ia', '').strip()

    resposta_ia = None
    ia_contexto = {}

    if view == 'ia':
        ia_contexto = ia_utils.obter_contexto_dados()
        if pergunta_ia:
            resposta_ia = ia_utils.processar_pergunta_ia(pergunta_ia)

    filtros_aplicados = bool(
        tipo or especialidade or grupo_exame or detalhar_especialidade or sexo or paciente or profissional or data_inicio_raw or data_fim_raw or situacao in ('EM_ESPERA', 'RETIRADOS') or financiamento or tempo_espera or view != 'resumo' or pergunta_ia
    )

    resumo = []
    solicitacoes_sem_financiamento = []
    pacientes_por_sexo = []
    pacientes_mais_solicitacoes = []
    profissionais_relatorio = []
    especialidades_maior_espera = []
    relatorio_paciente = []
    paciente_relatorio = None
    idade_paciente = ''
    tempo_medio_espera = []
    relatorio_procedimentos_sintetico = []
    relatorio_procedimentos_detalhado = []
    texto_sintetico_relatorio = ''
    texto_detalhado_relatorio = ''
    total_registros = 0
    dados_procedimentos_geral = []
    graficos_relatorio = {
        'tipos': [],
        'financiamentos': [],
        'especialidades': [],
        'sexos': [],
        'tempo_espera': [],
        'itens_especialidade': [],
        'titulo_detalhamento_especialidade': '',
    }

    conn = conectar()
    c = conn.cursor()

    sexo_categoria = request.args.get('sexo_categoria', '').strip().upper()
    if sexo_categoria not in ('FEMININO', 'MASCULINO', 'OUTRO', 'NAO INFORMADO'):
        sexo_categoria = ''

    if view == 'sexo_detalhado':
        query_sexo_detalhado = '''
            SELECT
                p.id,
                p.nome,
                UPPER(COALESCE(p.sexo, '')) AS sexo,
                COUNT(*) AS total_atendimentos
            FROM solicitacao s
            INNER JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''
        params_sexo_detalhado = []

        if sexo_categoria == 'NAO INFORMADO':
            query_sexo_detalhado += (
                " AND UPPER(COALESCE(TRIM(p.sexo), '')) NOT IN "
                "('FEMININO', 'MASCULINO', 'OUTRO')"
            )
        elif sexo_categoria:
            query_sexo_detalhado += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_sexo_detalhado.append(sexo_categoria)

        if sexo:
            query_sexo_detalhado += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_sexo_detalhado.append(sexo)

        if situacao == 'RETIRADOS':
            query_sexo_detalhado += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_sexo_detalhado += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_sexo_detalhado += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_sexo_detalhado += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if profissional:
            query_sexo_detalhado += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_sexo_detalhado.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_sexo_detalhado += ' AND UPPER(s.tipo) = %s'
            params_sexo_detalhado.append(tipo)

        if financiamento:
            query_sexo_detalhado += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_sexo_detalhado.append(financiamento)

        if especialidade:
            query_sexo_detalhado += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_sexo_detalhado.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_sexo_detalhado = adicionar_filtro_grupo_exame_relatorio(
            query_sexo_detalhado, params_sexo_detalhado, grupo_exame
        )

        if data_inicio:
            campo_data = 's.data_entrada' if situacao == 'EM_ESPERA' else 's.data_realizacao'
            query_sexo_detalhado += f' AND {campo_data} >= %s'
            params_sexo_detalhado.append(data_inicio)

        if data_fim:
            campo_data = 's.data_entrada' if situacao == 'EM_ESPERA' else 's.data_realizacao'
            query_sexo_detalhado += f' AND {campo_data} <= %s'
            params_sexo_detalhado.append(data_fim)

        query_sexo_detalhado += ' GROUP BY p.id, p.nome, p.sexo ORDER BY p.nome ASC'
        c.execute(query_sexo_detalhado, params_sexo_detalhado)
        pacientes_por_sexo = c.fetchall()

    elif view == 'financiamento_nao_informado':
        query_sem_financiamento = '''
            SELECT
                s.id,
                p.id AS paciente_id,
                p.nome AS paciente_nome,
                UPPER(s.tipo) AS tipo,
                s.especialidade,
                s.data_realizacao,
                s.conclusao,
                s.financiamento
            FROM solicitacao s
            LEFT JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
              AND UPPER(COALESCE(s.financiamento, '')) NOT IN ('SUS', 'CONVENIO')
        '''
        params_sem_financiamento = []

        if sexo:
            query_sem_financiamento += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_sem_financiamento.append(sexo)

        if situacao == 'RETIRADOS':
            query_sem_financiamento += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_sem_financiamento += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_sem_financiamento += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_sem_financiamento += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if profissional:
            query_sem_financiamento += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_sem_financiamento.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_sem_financiamento += ' AND UPPER(s.tipo) = %s'
            params_sem_financiamento.append(tipo)

        if especialidade:
            query_sem_financiamento += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_sem_financiamento.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_sem_financiamento = adicionar_filtro_grupo_exame_relatorio(
            query_sem_financiamento, params_sem_financiamento, grupo_exame
        )

        if data_inicio:
            campo_data = 's.data_entrada' if situacao == 'EM_ESPERA' else 's.data_realizacao'
            query_sem_financiamento += f' AND {campo_data} >= %s'
            params_sem_financiamento.append(data_inicio)

        if data_fim:
            campo_data = 's.data_entrada' if situacao == 'EM_ESPERA' else 's.data_realizacao'
            query_sem_financiamento += f' AND {campo_data} <= %s'
            params_sem_financiamento.append(data_fim)

        query_sem_financiamento += ' ORDER BY s.data_realizacao DESC NULLS LAST, s.data_entrada DESC NULLS LAST, p.nome ASC'
        c.execute(query_sem_financiamento, params_sem_financiamento)
        solicitacoes_sem_financiamento = c.fetchall()

    elif view == 'resumo':
        query_resumo = '''
            SELECT
                s.especialidade,
                COUNT(*) AS total_registros
            FROM solicitacao s
            LEFT JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''
        params_resumo = []

        if sexo:
            query_resumo += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_resumo.append(sexo)

        if situacao == 'RETIRADOS':
            query_resumo += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_resumo += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_resumo += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_resumo += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if profissional:
            query_resumo += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_resumo.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_resumo += ' AND UPPER(s.tipo) = %s'
            params_resumo.append(tipo)

        if financiamento:
            query_resumo += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_resumo.append(financiamento)

        if especialidade:
            query_resumo += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_resumo.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_resumo = adicionar_filtro_grupo_exame_relatorio(
            query_resumo, params_resumo, grupo_exame
        )

        if data_inicio:
            if situacao == 'EM_ESPERA':
                query_resumo += ' AND s.data_entrada >= %s'
            else:
                query_resumo += ' AND s.data_realizacao >= %s'
            params_resumo.append(data_inicio)

        if data_fim:
            if situacao == 'EM_ESPERA':
                query_resumo += ' AND s.data_entrada <= %s'
            else:
                query_resumo += ' AND s.data_realizacao <= %s'
            params_resumo.append(data_fim)

        query_resumo += ' GROUP BY s.especialidade ORDER BY total_registros DESC, s.especialidade'
        c.execute(query_resumo, params_resumo)
        resumo = agrupar_resumo_por_principio(c.fetchall())


    elif view == 'pacientes_mais_solicitacoes':
        query_pacientes_top = '''
            SELECT
                p.id,
                p.nome,
                COUNT(s.id) AS total_solicitacoes,
                MIN(s.data_solicitacao) AS data_solicitacao,
                MIN(s.data_realizacao) AS data_retirada
            FROM paciente p
            INNER JOIN solicitacao s ON s.paciente_id = p.id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''
        params_pacientes_top = []

        if situacao == 'RETIRADOS':
            query_pacientes_top += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_pacientes_top += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_pacientes_top += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_pacientes_top += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if profissional:
            query_pacientes_top += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_pacientes_top.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_pacientes_top += ' AND UPPER(s.tipo) = %s'
            params_pacientes_top.append(tipo)

        if financiamento:
            query_pacientes_top += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_pacientes_top.append(financiamento)

        if sexo:
            query_pacientes_top += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_pacientes_top.append(sexo)

        query_pacientes_top = adicionar_filtro_grupo_exame_relatorio(
            query_pacientes_top, params_pacientes_top, grupo_exame
        )

        if data_inicio:
            if situacao == 'EM_ESPERA':
                query_pacientes_top += ' AND s.data_entrada >= %s'
            else:
                query_pacientes_top += ' AND s.data_realizacao >= %s'
            params_pacientes_top.append(data_inicio)

        if data_fim:
            if situacao == 'EM_ESPERA':
                query_pacientes_top += ' AND s.data_entrada <= %s'
            else:
                query_pacientes_top += ' AND s.data_realizacao <= %s'
            params_pacientes_top.append(data_fim)

        if ordenacao == 'nome_asc':
            query_pacientes_top += ' GROUP BY p.id, p.nome ORDER BY p.nome ASC LIMIT 50'
        elif ordenacao == 'nome_desc':
            query_pacientes_top += ' GROUP BY p.id, p.nome ORDER BY p.nome DESC LIMIT 50'
        elif ordenacao == 'data_asc':
            query_pacientes_top += ' GROUP BY p.id, p.nome ORDER BY MIN(s.data_solicitacao) ASC, p.nome ASC LIMIT 50'
        else:
            query_pacientes_top += ' GROUP BY p.id, p.nome ORDER BY MIN(s.data_solicitacao) DESC, p.nome ASC LIMIT 50'
        c.execute(query_pacientes_top, params_pacientes_top)
        pacientes_mais_solicitacoes = c.fetchall()

    elif view == 'profissionais_solicitantes':
        # Realizadas x em espera por profissional; período filtrado pela data de entrada
        query_profissionais = '''
            SELECT
                COALESCE(NULLIF(TRIM(s.profissional_solicitante), ''), 'NÃO INFORMADO') AS profissional,
                COALESCE(NULLIF(TRIM(s.ocupacao), ''), '-') AS ocupacao,
                COUNT(*) FILTER (
                    WHERE s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''
                      AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'
                ) AS realizadas,
                COUNT(*) FILTER (
                    WHERE s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = ''
                ) AS em_espera
            FROM solicitacao s
            LEFT JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''
        params_profissionais = []

        if sexo:
            query_profissionais += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_profissionais.append(sexo)

        if profissional:
            query_profissionais += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_profissionais.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_profissionais += ' AND UPPER(s.tipo) = %s'
            params_profissionais.append(tipo)

        if financiamento:
            query_profissionais += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_profissionais.append(financiamento)

        if especialidade:
            query_profissionais += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_profissionais.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_profissionais = adicionar_filtro_grupo_exame_relatorio(
            query_profissionais, params_profissionais, grupo_exame
        )

        if data_inicio:
            query_profissionais += ' AND s.data_entrada >= %s'
            params_profissionais.append(data_inicio)

        if data_fim:
            query_profissionais += ' AND s.data_entrada <= %s'
            params_profissionais.append(data_fim)

        query_profissionais += '''
            GROUP BY 1, 2
            ORDER BY (COUNT(*) FILTER (
                WHERE (s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''
                       AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO')
                   OR s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = ''
            )) DESC, 1
        '''
        c.execute(query_profissionais, params_profissionais)
        profissionais_relatorio = c.fetchall()

    elif view == 'especialidades_maior_espera':
        query_espera = '''
            SELECT
                s.especialidade,
                AVG(DATE(%s) - DATE(s.data_entrada))::numeric(10,1) AS tempo_medio_dias,
                COUNT(*) AS total_registros
            FROM solicitacao s
            LEFT JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''
        params_espera = []

        if situacao == 'RETIRADOS':
            query_espera = query_espera.replace('%s', 'CURRENT_DATE')
            query_espera += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_espera = query_espera.replace('%s', 'CURRENT_DATE')
            query_espera += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_espera = query_espera.replace('%s', 's.data_realizacao')
            query_espera += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_espera += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if sexo:
            query_espera += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_espera.append(sexo)

        if profissional:
            query_espera += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_espera.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_espera += ' AND UPPER(s.tipo) = %s'
            params_espera.append(tipo)

        if financiamento:
            query_espera += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_espera.append(financiamento)

        if especialidade:
            query_espera += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_espera.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_espera = adicionar_filtro_grupo_exame_relatorio(
            query_espera, params_espera, grupo_exame
        )

        if data_inicio:
            if situacao == 'EM_ESPERA':
                query_espera += ' AND s.data_entrada >= %s'
            else:
                query_espera += ' AND s.data_realizacao >= %s'
            params_espera.append(data_inicio)

        if data_fim:
            if situacao == 'EM_ESPERA':
                query_espera += ' AND s.data_entrada <= %s'
            else:
                query_espera += ' AND s.data_realizacao <= %s'
            params_espera.append(data_fim)

        query_espera += ' GROUP BY s.especialidade ORDER BY tempo_medio_dias DESC, s.especialidade LIMIT 50'
        c.execute(query_espera, params_espera)
        especialidades_maior_espera = c.fetchall()

    if view == 'resumo':
        params_procedimentos_geral = []
        query_procedimentos_geral = '''
            SELECT
                s.especialidade,
                s.data_realizacao,
                p.nome AS paciente_nome,
                UPPER(s.tipo) AS tipo,
                UPPER(COALESCE(s.financiamento, '')) AS financiamento,
                UPPER(COALESCE(p.sexo, '')) AS sexo
            FROM solicitacao s
            LEFT JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''

        if sexo:
            query_procedimentos_geral += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_procedimentos_geral.append(sexo)

        if situacao == 'RETIRADOS':
            query_procedimentos_geral += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_procedimentos_geral += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_procedimentos_geral += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_procedimentos_geral += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if profissional:
            query_procedimentos_geral += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_procedimentos_geral.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_procedimentos_geral += ' AND UPPER(s.tipo) = %s'
            params_procedimentos_geral.append(tipo)

        if financiamento:
            query_procedimentos_geral += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_procedimentos_geral.append(financiamento)

        if especialidade:
            query_procedimentos_geral += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_procedimentos_geral.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_procedimentos_geral = adicionar_filtro_grupo_exame_relatorio(
            query_procedimentos_geral, params_procedimentos_geral, grupo_exame
        )

        if data_inicio:
            if situacao == 'EM_ESPERA':
                query_procedimentos_geral += ' AND s.data_entrada >= %s'
            else:
                query_procedimentos_geral += ' AND s.data_realizacao >= %s'
            params_procedimentos_geral.append(data_inicio)

        if data_fim:
            if situacao == 'EM_ESPERA':
                query_procedimentos_geral += ' AND s.data_entrada <= %s'
            else:
                query_procedimentos_geral += ' AND s.data_realizacao <= %s'
            params_procedimentos_geral.append(data_fim)

        c.execute(query_procedimentos_geral, params_procedimentos_geral)
        dados_procedimentos_geral = []
        for row in c.fetchall():
            dados_procedimentos_geral.append({
                'paciente_nome': row[2] if row[2] else '',
                'procedimento': row[0] if row[0] else '',
                'tipo': row[3] if row[3] else '',
                'financiamento': row[4] if row[4] else '',
                'sexo': row[5] if len(row) > 5 and row[5] else '',
            })

        def montar_dados_grafico(chave, rotulos):
            contagens = {rotulo: 0 for rotulo in rotulos}
            for item in dados_procedimentos_geral:
                valor = item.get(chave, '')
                if chave == 'financiamento':
                    valor = {
                        'SUS': 'SUS',
                        'CONVENIO': 'RECURSOS PROPRIOS',
                    }.get(valor, 'NAO INFORMADO')
                elif chave == 'tipo':
                    valor = {
                        'CONSULTA': 'CONSULTAS',
                        'EXAME': 'EXAMES',
                        'CIRURGIA': 'CIRURGIAS',
                        'PROCEDIMENTO': 'PROCEDIMENTOS',
                    'FISIOTERAPIA': 'FISIOTERAPIAS',
                    }.get(valor, 'OUTROS')
                elif chave == 'sexo':
                    valor = valor if valor in {'FEMININO', 'MASCULINO', 'OUTRO'} else 'NAO INFORMADO'
                else:
                    valor = valor or 'SEM ESPECIALIDADE'
                if valor in contagens:
                    contagens[valor] += 1

            total = sum(contagens.values())
            return [
                {
                    'label': label,
                    'total': total_item,
                    'percentual': round((total_item / total) * 100, 1) if total else 0,
                }
                for label, total_item in contagens.items()
                if total_item
            ]

        graficos_relatorio['tipos'] = montar_dados_grafico(
            'tipo', ['CONSULTAS', 'EXAMES', 'CIRURGIAS', 'PROCEDIMENTOS', 'FISIOTERAPIAS', 'OUTROS']
        )
        graficos_relatorio['financiamentos'] = montar_dados_grafico(
            'financiamento', ['SUS', 'RECURSOS PROPRIOS', 'NAO INFORMADO']
        )
        graficos_relatorio['sexos'] = montar_dados_grafico(
            'sexo', ['FEMININO', 'MASCULINO', 'OUTRO', 'NAO INFORMADO']
        )
        total_resumo_graficos = sum(item[1] for item in resumo) if resumo else 0
        graficos_relatorio['especialidades'] = [
            {
                'label': especialidade_item or 'SEM ESPECIALIDADE',
                'total': total_item,
                'percentual': round((total_item / total_resumo_graficos) * 100, 1) if total_resumo_graficos else 0,
                'principio': _classificar_principio_procedimento(especialidade_item),
            }
            for especialidade_item, total_item in resumo[:10]
        ]
        principios_disponiveis = {
            item['principio'] for item in graficos_relatorio['especialidades']
        }
        if detalhar_especialidade in principios_disponiveis:
            graficos_relatorio['itens_especialidade'] = gerar_detalhamento_principio_procedimento(
                dados_procedimentos_geral, detalhar_especialidade
            )
            graficos_relatorio['titulo_detalhamento_especialidade'] = (
                _rotular_principio_procedimento(detalhar_especialidade)
            )
        relatorio_procedimentos_sintetico = gerar_relatorio_procedimentos_sintetico(dados_procedimentos_geral)
        relatorio_procedimentos_detalhado = gerar_relatorio_procedimentos_detalhado(dados_procedimentos_geral, incluir_pacientes=False)
        texto_sintetico_relatorio = '\n'.join(relatorio_procedimentos_sintetico)
        texto_detalhado_relatorio = '\n'.join(relatorio_procedimentos_detalhado)

    if view == 'paciente':
        relatorio_paciente = []
        paciente_relatorio = None
        if paciente:
            paciente_id_normalizado = normalizar_documento(paciente)
            texto_paciente = normalizar_texto_busca(paciente)
            params_paciente = []
            query_paciente = '''
                SELECT id, nome, nascimento, sus
                FROM paciente
                WHERE (
                   regexp_replace(COALESCE(id, ''), '\\D', '', 'g') LIKE %s
                   OR regexp_replace(COALESCE(sus, ''), '\\D', '', 'g') LIKE %s
                   OR translate(UPPER(COALESCE(nome, '')), 'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', 'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s
                   OR UPPER(COALESCE(nome, '')) LIKE %s
                )
            '''
            params_paciente.append(f"%{paciente_id_normalizado}%")
            params_paciente.append(f"%{paciente_id_normalizado}%")
            params_paciente.append(f"%{texto_paciente}%")
            params_paciente.append(f"%{paciente.upper()}%")
            if sexo:
                query_paciente += " AND UPPER(COALESCE(sexo, '')) = %s"
                params_paciente.append(sexo)
            query_paciente += ' LIMIT 1'
            c.execute(query_paciente, params_paciente)
            paciente_relatorio = c.fetchone()

            if paciente_relatorio:
                query_solicitacoes_paciente = '''
                    SELECT
                        id,
                        data_solicitacao,
                        data_entrada,
                        tipo,
                        especialidade,
                        prioridade,
                        status,
                        data_realizacao,
                        unidade_realizadora,
                        conclusao,
                        financiamento
                    FROM solicitacao s
                    WHERE s.paciente_id = %s
                      AND UPPER(COALESCE(s.conclusao, '')) <> 'CANCELADO'
                    '''
                if situacao == 'REALIZADOS':
                    query_solicitacoes_paciente = query_solicitacoes_paciente.replace(
                        "AND UPPER(COALESCE(s.conclusao, '')) <> 'CANCELADO'",
                        "AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'RETIRADO')"
                    )
                params_solicitacoes_paciente = [paciente_relatorio[0]]
                query_solicitacoes_paciente = adicionar_filtro_grupo_exame_relatorio(
                    query_solicitacoes_paciente, params_solicitacoes_paciente, grupo_exame
                )
                query_solicitacoes_paciente += (
                    ' ORDER BY data_solicitacao ASC NULLS LAST, data_entrada ASC NULLS LAST'
                )
                c.execute(query_solicitacoes_paciente, params_solicitacoes_paciente)
                relatorio_paciente = c.fetchall()

        idade_paciente = calcular_idade(paciente_relatorio[2] if paciente_relatorio and len(paciente_relatorio) > 2 else None) if paciente_relatorio else ''
        dados_procedimentos = [{
            'paciente_nome': paciente_relatorio[1] if paciente_relatorio else '',
            'procedimento': solicitacao[4] if len(solicitacao) > 4 else ''
        } for solicitacao in relatorio_paciente]
        relatorio_procedimentos_sintetico = gerar_relatorio_procedimentos_sintetico(dados_procedimentos)
        relatorio_procedimentos_detalhado = gerar_relatorio_procedimentos_detalhado(dados_procedimentos)
        texto_sintetico_relatorio = '\n'.join(relatorio_procedimentos_sintetico)
        texto_detalhado_relatorio = '\n'.join(relatorio_procedimentos_detalhado)

    if (tempo_espera or especialidade) and view == 'resumo':
        query_tempo = '''
            SELECT
                UPPER(s.tipo) AS tipo,
                AVG(DATE(s.data_realizacao) - DATE(s.data_entrada))::numeric(10,1) AS tempo_medio_dias
            FROM solicitacao s
            LEFT JOIN paciente p ON p.id = s.paciente_id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''
        params_tempo = []

        if sexo:
            query_tempo += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_tempo.append(sexo)

        if profissional:
            query_tempo += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_tempo.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_tempo += ' AND UPPER(s.tipo) = %s'
            params_tempo.append(tipo)

        if financiamento:
            query_tempo += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_tempo.append(financiamento)

        if especialidade:
            query_tempo += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_tempo.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_tempo = adicionar_filtro_grupo_exame_relatorio(
            query_tempo, params_tempo, grupo_exame
        )

        if situacao == 'RETIRADOS':
            query_tempo += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_tempo += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_tempo += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_tempo += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if data_inicio:
            if situacao == 'EM_ESPERA':
                query_tempo += ' AND s.data_entrada >= %s'
            else:
                query_tempo += ' AND s.data_realizacao >= %s'
            params_tempo.append(data_inicio)

        if data_fim:
            if situacao == 'EM_ESPERA':
                query_tempo += ' AND s.data_entrada <= %s'
            else:
                query_tempo += ' AND s.data_realizacao <= %s'
            params_tempo.append(data_fim)

        query_tempo += ' GROUP BY UPPER(s.tipo) ORDER BY UPPER(s.tipo)'
        c.execute(query_tempo, params_tempo)
        tempo_medio_espera = c.fetchall()
        if especialidade:
            medias_validas = [
                float(item[1]) for item in tempo_medio_espera
                if item[1] is not None
            ]
            maior_media = max(medias_validas, default=0)
            graficos_relatorio['tempo_espera'] = [
                {
                    'tipo': item[0],
                    'media_dias': float(item[1]),
                    'percentual': round((float(item[1]) / maior_media) * 100, 1)
                    if maior_media else 0,
                }
                for item in tempo_medio_espera
                if item[1] is not None
            ]

    conn.close()

    if formato == 'csv' and view == 'resumo':
        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        writer.writerow([
            'Especialidade',
            'Quantidade Retirada' if situacao == 'RETIRADOS' else ('Quantidade em Espera' if situacao == 'EM_ESPERA' else 'Quantidade Realizada')
        ])

        for r in resumo:
            writer.writerow([
                r[0] if r[0] else '',
                r[1]
            ])

        csv_content = output.getvalue()
        output.close()

        prefixo_arquivo = 'relatorio_retirados' if situacao == 'RETIRADOS' else ('relatorio_em_espera' if situacao == 'EM_ESPERA' else 'relatorio_realizados')
        nome_arquivo = f"{prefixo_arquivo}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        return Response(
            '\ufeff' + csv_content,
            mimetype='text/csv; charset=utf-8',
            headers={
                'Content-Disposition': f'attachment; filename={nome_arquivo}'
            }
        )

    if formato == 'csv' and view == 'paciente':
        output = io.StringIO()
        writer = csv.writer(output, delimiter=';')
        cabecalho_csv = ['ID Solicitação']
        if situacao != 'EM_ESPERA':
            cabecalho_csv.append('Data Solicitação')
        cabecalho_csv.extend([
            'Data Entrada',
            'Tipo',
            'Idade',
            'Especialidade',
            'Prioridade',
            'Status',
            'Data Solicitação' if situacao == 'EM_ESPERA' else ('Data de Retirada' if situacao == 'RETIRADOS' else 'Data Realização'),
            'Unidade Realizadora',
            'Financiamento',
            'Conclusão'
        ])
        writer.writerow(cabecalho_csv)

        for s in relatorio_paciente:
            linha_csv = [s[0]]
            if situacao != 'EM_ESPERA':
                linha_csv.append(s[1])
            linha_csv.extend([
                s[2],
                s[3],
                idade_paciente,
                s[4],
                s[5],
                s[6],
                s[1] if situacao == 'EM_ESPERA' else s[7],
                s[8],
                s[10],
                formatar_conclusao_relatorio(s[9] if len(s) > 9 else '')
            ])
            writer.writerow(linha_csv)

        csv_content = output.getvalue()
        output.close()

        nome_arquivo = f"relatorio_paciente_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        return Response(
            '\ufeff' + csv_content,
            mimetype='text/csv; charset=utf-8',
            headers={
                'Content-Disposition': f'attachment; filename={nome_arquivo}'
            }
        )

    if formato == 'pdf' and view == 'paciente':
        pdf_content = gerar_pdf_relatorio_paciente(paciente_relatorio, relatorio_paciente)
        nome_arquivo = f"relatorio_paciente_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
        return Response(
            pdf_content,
            mimetype='application/pdf',
            headers={
                'Content-Disposition': f'attachment; filename={nome_arquivo}'
            }
        )

    if formato == 'pdf' and view == 'resumo':
        total_registros = sum(item[1] for item in resumo) if resumo else 0
        pacientes_por_especialidade = {}
        if resumo:
            conn_pacientes = conectar()
            cursor_pacientes = conn_pacientes.cursor()
            try:
                for especialidade_item, _ in resumo:
                    if not especialidade_item:
                        continue
                    filtro_prof_pdf = ''
                    params_pdf = [especialidade_item]
                    if profissional:
                        filtro_prof_pdf = " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
                        params_pdf.append(profissional.upper())
                    if sexo:
                        filtro_prof_pdf += " AND UPPER(COALESCE(p.sexo, '')) = %s"
                        params_pdf.append(sexo)
                    cursor_pacientes.execute(
                        '''
                        SELECT p.id, p.nome
                        FROM paciente p
                        INNER JOIN solicitacao s ON s.paciente_id = p.id
                        WHERE UPPER(COALESCE(s.especialidade, '')) = UPPER(%s)
                          AND UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
                          AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
                        ''' + filtro_prof_pdf + '''
                        GROUP BY p.id, p.nome
                        ORDER BY p.nome ASC
                        LIMIT 10
                        ''',
                        tuple(params_pdf)
                    )
                    pacientes_por_especialidade[especialidade_item] = cursor_pacientes.fetchall()
            finally:
                conn_pacientes.close()

        pdf_content = gerar_pdf_relatorio_resumo(
            resumo,
            tipo,
            especialidade_relatorio,
            data_inicio_raw,
            data_fim_raw,
            total_registros,
            pacientes_por_especialidade=pacientes_por_especialidade,
            graficos_relatorio=graficos_relatorio,
            incluir_nomes_resumo=(situacao != 'REALIZADOS'),
        )
        prefixo_arquivo = 'relatorio_retirados' if situacao == 'RETIRADOS' else ('relatorio_em_espera' if situacao == 'EM_ESPERA' else 'relatorio_realizados')
        nome_arquivo = f"{prefixo_arquivo}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
        return Response(
            pdf_content,
            mimetype='application/pdf',
            headers={
                'Content-Disposition': f'attachment; filename={nome_arquivo}'
            }
        )

    if view == 'resumo':
        total_registros = sum(item[1] for item in resumo) if resumo else 0
    elif view == 'pacientes_mais_solicitacoes':
        total_registros = sum(item[2] for item in pacientes_mais_solicitacoes) if pacientes_mais_solicitacoes else 0
    elif view == 'profissionais_solicitantes':
        total_registros = sum(item[2] + item[3] for item in profissionais_relatorio)
    elif view == 'especialidades_maior_espera':
        total_registros = sum(item[2] for item in especialidades_maior_espera) if especialidades_maior_espera else 0
    elif view == 'ia':
        total_registros = ia_contexto.get('total_solicitacoes', 0) if ia_contexto else 0
    elif view == 'paciente':
        total_registros = len(relatorio_paciente) if 'relatorio_paciente' in locals() else 0
    elif view == 'financiamento_nao_informado':
        total_registros = len(solicitacoes_sem_financiamento)
    elif view == 'sexo_detalhado':
        total_registros = len(pacientes_por_sexo)

    pacientes_especialidade = []
    mostrar_tipos_radiografia_relatorio = (
        'RADIOGRAFIA' in normalizar_texto_busca(especialidade)
        or grupo_exame == 'RADIOGRAFIA'
    )
    if especialidade or grupo_exame:
        especialidades_solicitadas_expr = '''
            STRING_AGG(
                DISTINCT NULLIF(TRIM(s.especialidade), ''),
                '||' ORDER BY NULLIF(TRIM(s.especialidade), '')
            ) AS especialidades_solicitadas
        '''
        tipos_radiografia_expr = 'NULL AS tipos_radiografia'
        if mostrar_tipos_radiografia_relatorio:
            tipos_radiografia_expr = '''
                STRING_AGG(s.especialidade, '||' ORDER BY s.data_entrada DESC, s.id DESC) AS tipos_radiografia
            '''

        query_pacientes = '''
            SELECT
                p.id,
                p.nome,
                COUNT(s.id) AS total_solicitacoes,
                MIN(s.data_solicitacao) AS data_solicitacao,
                p.nascimento AS nascimento_paciente,
                {especialidades_solicitadas_expr},
                {tipos_radiografia_expr},
                MIN(s.data_realizacao) AS data_retirada
            FROM paciente p
            INNER JOIN solicitacao s ON s.paciente_id = p.id
            WHERE UPPER(s.tipo) IN ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA')
              AND UPPER(COALESCE(s.conclusao, '')) NOT IN ('CANCELADO', 'OBITO')
        '''.format(
            especialidades_solicitadas_expr=especialidades_solicitadas_expr,
            tipos_radiografia_expr=tipos_radiografia_expr,
        )
        params_pacientes = []
        if especialidade:
            query_pacientes += (
                " AND translate(UPPER(COALESCE(s.especialidade, '')), "
                "'ÁÀÂÃÄÉÈÊËÍÌÎÏÓÒÔÕÖÚÙÛÜÇ', "
                "'AAAAAEEEEIIIIOOOOOUUUUC') LIKE %s"
            )
            params_pacientes.append(f"%{normalizar_texto_busca(especialidade)}%")

        query_pacientes = adicionar_filtro_grupo_exame_relatorio(
            query_pacientes, params_pacientes, grupo_exame
        )

        if financiamento:
            query_pacientes += " AND UPPER(COALESCE(s.financiamento, '')) = %s"
            params_pacientes.append(financiamento)

        if sexo:
            query_pacientes += " AND UPPER(COALESCE(p.sexo, '')) = %s"
            params_pacientes.append(sexo)

        if situacao == 'RETIRADOS':
            query_pacientes += " AND UPPER(COALESCE(s.conclusao, '')) = 'RETIRADO'"
        elif situacao == 'EM_ESPERA':
            query_pacientes += " AND (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')"
        else:
            query_pacientes += " AND s.data_realizacao IS NOT NULL AND TRIM(s.data_realizacao) <> ''"
            query_pacientes += " AND UPPER(COALESCE(s.conclusao, '')) <> 'RETIRADO'"

        if profissional:
            query_pacientes += " AND UPPER(TRIM(COALESCE(s.profissional_solicitante, ''))) = %s"
            params_pacientes.append(profissional.upper())

        if tipo in tipos_relatorio_ativos():
            query_pacientes += ' AND UPPER(s.tipo) = %s'
            params_pacientes.append(tipo)

        if data_inicio:
            if situacao == 'EM_ESPERA':
                query_pacientes += ' AND s.data_entrada >= %s'
            else:
                query_pacientes += ' AND s.data_realizacao >= %s'
            params_pacientes.append(data_inicio)

        if data_fim:
            if situacao == 'EM_ESPERA':
                query_pacientes += ' AND s.data_entrada <= %s'
            else:
                query_pacientes += ' AND s.data_realizacao <= %s'
            params_pacientes.append(data_fim)

        if ordenacao == 'nome_asc':
            query_pacientes += ' GROUP BY p.id, p.nome ORDER BY p.nome ASC'
        elif ordenacao == 'nome_desc':
            query_pacientes += ' GROUP BY p.id, p.nome ORDER BY p.nome DESC'
        elif ordenacao == 'data_asc':
            query_pacientes += ' GROUP BY p.id, p.nome ORDER BY MIN(s.data_solicitacao) ASC, p.nome ASC'
        elif ordenacao == 'data_desc':
            query_pacientes += ' GROUP BY p.id, p.nome ORDER BY MIN(s.data_solicitacao) DESC, p.nome ASC'
        elif ordenacao == 'idade_desc':
            query_pacientes += ' GROUP BY p.id, p.nome ORDER BY p.nascimento DESC NULLS LAST, p.nome ASC'
        else:
            query_pacientes += ' GROUP BY p.id, p.nome ORDER BY p.nascimento ASC NULLS LAST, p.nome ASC'

        conn = conectar()
        c = conn.cursor()
        c.execute(query_pacientes, params_pacientes)
        pacientes_raw = c.fetchall()
        pacientes_especialidade = []
        for paciente_row in pacientes_raw:
            idade = calcular_idade(paciente_row[4])
            pacientes_especialidade.append((
                paciente_row[0],
                paciente_row[1],
                paciente_row[2],
                paciente_row[3],
                idade,
                paciente_row[5] if len(paciente_row) > 5 else None,
                paciente_row[6] if len(paciente_row) > 6 else None,
                paciente_row[7] if len(paciente_row) > 7 else None,
            ))
        conn.close()

    profissionais_catalogo = listar_profissionais_relatorio(
        especialidade=especialidade,
        situacao=situacao,
        tipo=tipo,
        sexo=sexo,
        financiamento=financiamento,
        data_inicio=data_inicio,
        data_fim=data_fim,
    )
    if profissional and profissional.upper() not in {nome.upper() for nome in profissionais_catalogo}:
        profissionais_catalogo.append(profissional)
        profissionais_catalogo.sort(key=str.upper)

    return render_template(
        'relatorios.html',
        tipo=tipo,
        especialidade=especialidade,
        grupo_exame=grupo_exame,
        detalhar_especialidade=detalhar_especialidade,
        grupos_exames_relatorio=GRUPOS_EXAMES_RELATORIO,
        sexo=sexo,
        situacao=situacao,
        data_inicio=data_inicio_raw,
        data_fim=data_fim_raw,
        financiamento=financiamento,
        tempo_espera=tempo_espera,
        view=view,
        pergunta_ia=pergunta_ia,
        resposta_ia=resposta_ia,
        ia_contexto=ia_contexto,
        filtros_aplicados=filtros_aplicados,
        ordenacao=ordenacao,
        paciente=paciente,
        relatorio_paciente=relatorio_paciente,
        paciente_relatorio=paciente_relatorio,
        idade_paciente=idade_paciente,
        relatorio_procedimentos_sintetico=relatorio_procedimentos_sintetico,
        relatorio_procedimentos_detalhado=relatorio_procedimentos_detalhado,
        texto_sintetico_relatorio=texto_sintetico_relatorio,
        texto_detalhado_relatorio=texto_detalhado_relatorio,
        resumo=resumo,
        solicitacoes_sem_financiamento=solicitacoes_sem_financiamento,
        total_registros=total_registros,
        pacientes_mais_solicitacoes=pacientes_mais_solicitacoes,
        profissional=profissional,
        profissionais_relatorio=profissionais_relatorio,
        profissionais_catalogo=profissionais_catalogo,
        especialidades_relatorio=listar_especialidades(tipo if tipo else None),
        especialidades_maior_espera=especialidades_maior_espera,
        pacientes_especialidade=pacientes_especialidade,
        tempo_medio_espera=tempo_medio_espera,
        mostrar_tipos_radiografia_relatorio=mostrar_tipos_radiografia_relatorio,
        graficos_relatorio=graficos_relatorio,
        sexo_categoria=sexo_categoria,
        pacientes_por_sexo=pacientes_por_sexo,
    )

@app.route('/nova_solicitacao', methods=['GET', 'POST'])
def nova_solicitacao():
    origem_retorno = normalizar_url_retorno(
        request.form.get('next') or request.args.get('next'),
        fallback=url_for('solicitacoes')
    )
    form_data = {
        'paciente_id': request.form.get('paciente_id', '').strip(),
        'data_solicitacao': request.form.get('data_solicitacao', '').strip(),
        'data_entrada': request.form.get('data_entrada', '').strip(),
        'profissional_solicitante': request.form.get('profissional_solicitante', '').strip(),
        'ocupacao': request.form.get('ocupacao', '').strip(),
        'unidade_solicitante': request.form.get('unidade_solicitante', '').strip(),
        'tipo': request.form.get('tipo', ''),
        'especialidade': request.form.get('especialidade', '').strip(),
        'especialidades_multiplas': request.form.getlist('especialidades_multiplas'),
        'prioridade': request.form.get('prioridade', ''),
        'status': request.form.get('status', ''),
        'sistema_insercao': request.form.get('sistema_insercao', '').strip(),
        'quantidade_solicitacoes': request.form.get('quantidade_solicitacoes', '1').strip(),
        'data_insercao': request.form.get('data_insercao', '').strip(),
        'cid': request.form.get('cid', '').strip(),
        'resumo_clinico': request.form.get('resumo_clinico', '').strip(),
        'data_retorno': request.form.get('data_retorno', '').strip(),
    }

    tipo_selecionado = form_data['tipo'].strip().upper()
    especialidades_filtradas = [e for e in listar_especialidades(tipo_selecionado if tipo_selecionado in tipos_relatorio_ativos() else None) if especialidade_permitida(e)]

    def render_nova_solicitacao_page():
        return render_template(
            'nova_solicitacao.html',
            especialidades=especialidades_filtradas,
            sistemas_insercao=listar_sistemas_insercao(),
            sistemas_insercao_catalogo=listar_sistemas_insercao_catalogo(),
            profissionais_solicitantes=listar_catalogo_solicitante('profissional_solicitante'),
            ocupacoes=listar_catalogo_solicitante('ocupacao'),
            unidades_solicitantes=listar_catalogo_solicitante('unidade_solicitante'),
            form_data=form_data,
            origem_retorno=origem_retorno,
        )

    if request.method == 'POST':
        paciente_id = form_data['paciente_id']
        paciente_id_resolvido = resolver_id_paciente(paciente_id)
        data_solicitacao = normalizar_data_para_iso(form_data['data_solicitacao'])
        data_entrada = normalizar_data_para_iso(form_data['data_entrada'])
        data_insercao = datetime.now().strftime('%Y-%m-%d')
        tipo = request.form['tipo']
        especialidade = request.form.get('especialidade', '').strip().upper()
        especialidades_multiplas = [e.strip().upper() for e in request.form.getlist('especialidades_multiplas') if e.strip()]
        prioridade = request.form['prioridade']
        encaminhamento = request.form.get('encaminhamento', '').upper() if request.form.get('encaminhamento') else None
        status = request.form['status']
        sistema_insercao = request.form.get('sistema_insercao', '').strip().upper() or None
        cid = request.form.get('cid', '').strip().upper() or None
        resumo_clinico = request.form.get('resumo_clinico', '').strip() or None
        quantidade_raw = request.form.get('quantidade_solicitacoes', '1').strip()
        try:
            quantidade_solicitacoes = int(quantidade_raw)
        except (TypeError, ValueError):
            quantidade_solicitacoes = 1
        data_insercao_form = request.form.get('data_insercao', '').strip()
        if data_insercao_form:
            data_insercao = normalizar_data_para_iso(data_insercao_form) or datetime.now().strftime('%Y-%m-%d')
        data_realizacao = normalizar_data_para_iso(request.form.get('data_realizacao'))
        data_retorno = normalizar_data_para_iso(request.form.get('data_retorno'))
        unidade_realizadora = request.form.get('unidade_realizadora', '').upper() if request.form.get('unidade_realizadora') else None
        profissional_solicitante = form_data['profissional_solicitante'] or None
        # Os dados profissionais vêm do cadastro, nunca do que foi enviado pelo formulário.
        ocupacao = None
        if profissional_solicitante:
            profissional_catalogo = next(
                (
                    i for i in listar_catalogo_solicitante('profissional_solicitante')
                    if i['valor'].upper() == profissional_solicitante.upper()
                ),
                None,
            )
            ocupacao = formatar_ocupacao_profissional(profissional_catalogo) or None
        unidade_solicitante = form_data['unidade_solicitante'] or None

        # Validar datas futuras
        if data_solicitacao and eh_data_futura(data_solicitacao):
            flash('Data de Solicitação não pode ser no futuro.', 'warning')
            return render_nova_solicitacao_page()

        if data_entrada and eh_data_futura(data_entrada):
            flash('Data de Entrada não pode ser no futuro.', 'warning')
            return render_nova_solicitacao_page()

        if data_insercao and eh_data_futura(data_insercao):
            flash('Data de Inserção não pode ser no futuro.', 'warning')
            return render_nova_solicitacao_page()

        if status == 'RETORNO' and not data_retorno:
            flash('Informe a data de previsão de retorno quando o status for Retorno.', 'warning')
            return render_nova_solicitacao_page()

        if not paciente_id_resolvido:
            flash('Paciente não encontrado. Selecione um paciente válido pelo CPF, SUS ou nome.', 'warning')
            return render_nova_solicitacao_page()

        if quantidade_solicitacoes < 1:
            flash('A quantidade de solicitações deve ser maior ou igual a 1.', 'warning')
            return render_nova_solicitacao_page()

        if quantidade_solicitacoes > 100:
            flash('Quantidade máxima permitida por envio: 100 solicitações.', 'warning')
            return render_nova_solicitacao_page()

        if tipo == 'EXAME':
            if not especialidades_multiplas and especialidade:
                especialidades = [e.strip().upper() for e in re.split(r'[;,]+', especialidade) if e.strip()]
            else:
                especialidades = especialidades_multiplas
        else:
            especialidades = [especialidade] if especialidade else []

        especialidades_sigtap = buscar_sigtap_exatos(especialidades)

        if len(especialidades) == 1 and quantidade_solicitacoes > 1 and not permite_replicar_solicitacao(tipo, especialidades[0]):
            flash(
                'A replicação em quantidade é permitida para exames anatomopatológicos/laboratoriais e fisioterapia.',
                'warning'
            )
            return render_nova_solicitacao_page()

        if not especialidades:
            flash('Informe a especialidade/descrição da solicitação.', 'warning')
            return render_nova_solicitacao_page()

        if not sistema_insercao:
            sistema_insercao = 'COPIRN'

        if perfil_setor() and any(not especialidade_permitida(esp) for esp in especialidades):
            flash('Seu perfil só pode criar solicitações das especialidades liberadas para o seu setor.', 'warning')
            return render_nova_solicitacao_page()

        especialidades_catalogo = listar_especialidades()
        especialidades_invalidas = [
            esp for esp in especialidades
            if esp not in especialidades_catalogo and esp not in especialidades_sigtap
        ]
        sistemas_catalogo = listar_sistemas_insercao()
        sistema_existe_catalogo = sistema_insercao in sistemas_catalogo

        if especialidades_invalidas and not apenas_admin():
            flash('A criação de nova especialidade é permitida apenas para administradores. Selecione apenas especialidades existentes.', 'warning')
            return render_nova_solicitacao_page()

        if not sistema_existe_catalogo and not apenas_admin():
            flash('A criação de novo sistema de inserção é permitida apenas para administradores. Selecione uma opção existente.', 'warning')
            return render_nova_solicitacao_page()

        conn = conectar()
        c = conn.cursor()
        solicitacoes_criadas = 0
        for especialidade_item in especialidades:
            replicar = (
                len(especialidades) == 1
                and quantidade_solicitacoes > 1
                and permite_replicar_solicitacao(tipo, especialidade_item)
            )
            repeticoes = quantidade_solicitacoes if replicar else 1
            for _ in range(repeticoes):
                c.execute(
                    "INSERT INTO solicitacao (paciente_id, data_solicitacao, data_entrada, profissional_solicitante, ocupacao, unidade_solicitante, data_insercao, data_realizacao, data_retorno, unidade_realizadora, tipo, especialidade, descricao, prioridade, encaminhamento, status, sistema_insercao, cid, resumo_clinico, criador_usuario_id, criador_nome) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        paciente_id_resolvido,
                        data_solicitacao,
                        data_entrada,
                        profissional_solicitante,
                        ocupacao,
                        unidade_solicitante,
                        data_insercao,
                        data_realizacao,
                        data_retorno,
                        unidade_realizadora,
                        tipo,
                        especialidade_item,
                        especialidade_item,
                        prioridade,
                        encaminhamento,
                        status,
                        sistema_insercao,
                        cid,
                        resumo_clinico,
                        session.get('usuario_id'),
                        session.get('usuario_nome'),
                    )
                )
                solicitacoes_criadas += 1
        if apenas_admin():
            for especialidade_item in especialidades:
                if especialidade_item not in especialidades_catalogo:
                    categoria_nova_sugestao = tipo if tipo in tipos_relatorio_ativos() else None
                    c.execute(
                        '''
                        INSERT INTO sugestao_solicitacao (tipo, valor, categoria)
                        VALUES (%s, %s, %s)
                        ON CONFLICT DO NOTHING
                        ''',
                        ('especialidade', especialidade_item, categoria_nova_sugestao)
                    )
        if apenas_admin() and not sistema_existe_catalogo:
            c.execute(
                '''
                INSERT INTO sugestao_solicitacao (tipo, valor)
                VALUES (%s, %s)
                ON CONFLICT DO NOTHING
                ''',
                ('sistema_insercao', sistema_insercao)
            )
        conn.commit()
        conn.close()
        if solicitacoes_criadas > 1:
            flash(f'{solicitacoes_criadas} solicitações criadas com sucesso para o paciente.', 'success')
        else:
            flash('Solicitação criada com sucesso.', 'success')
        return redirect(url_for('nova_solicitacao', next=origem_retorno))
    return render_nova_solicitacao_page()

@app.route('/cid_sugestoes')
def cid_sugestoes():
    query = request.args.get('query', '').strip()
    limit = request.args.get('limit', '40').strip()
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 40
    return jsonify(listar_cids_sugestoes(query=query, limit=limit))

@app.route('/admin/especialidades', methods=['POST'])
@login_required_admin
def adicionar_especialidade_admin():
    especialidade = request.form.get('especialidade_nova', '').strip().upper()
    categoria = request.form.get('categoria_nova', '').strip().upper()
    if not especialidade or categoria not in ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA'):
        flash('Informe a especialidade e selecione a categoria correta.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        INSERT INTO sugestao_solicitacao (tipo, valor, categoria)
        VALUES (%s, %s, %s)
        ON CONFLICT DO NOTHING
        ''',
        ('especialidade', especialidade, categoria)
    )
    inseriu = c.rowcount > 0
    conn.commit()
    conn.close()

    if inseriu:
        flash('Especialidade adicionada com sucesso ao catálogo.', 'success')
    else:
        flash('Essa especialidade já existe no catálogo.', 'info')

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/sistemas-insercao', methods=['POST'])
@login_required_admin
def adicionar_sistema_insercao_admin():
    sistema_insercao = request.form.get('sistema_insercao_novo', '').strip().upper()
    if not sistema_insercao:
        flash('Informe o sistema de inserção para adicionar ao catálogo.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        INSERT INTO sugestao_solicitacao (tipo, valor)
        VALUES (%s, %s)
        ON CONFLICT DO NOTHING
        ''',
        ('sistema_insercao', sistema_insercao)
    )
    inseriu = c.rowcount > 0
    conn.commit()
    conn.close()

    if inseriu:
        flash('Sistema de inserção adicionado com sucesso ao catálogo.', 'success')
    else:
        flash('Esse sistema de inserção já existe no catálogo.', 'info')

    return redirect(url_for('admin_catalogos'))

@app.route('/admin/catalogo-solicitante/adicionar', methods=['POST'])
@login_required_admin
def adicionar_catalogo_solicitante_admin():
    tipo = request.form.get('tipo', '').strip()
    valor = request.form.get('valor', '').strip().upper()
    ocupacao = request.form.get('ocupacao', '').strip().upper() or None
    conselho_profissional = request.form.get('conselho_profissional', '').strip().upper() or None
    numero_conselho = request.form.get('numero_conselho', '').strip() or None
    if tipo not in CATALOGOS_SOLICITANTE or not valor:
        flash('Informe o valor para adicionar ao catálogo.', 'warning')
        return redirect(url_for('admin_catalogos'))
    if tipo != 'profissional_solicitante':
        ocupacao = None
        conselho_profissional = None
        numero_conselho = None
    elif not ocupacao:
        flash('Informe a ocupação do profissional.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    if tipo == 'profissional_solicitante':
        duplicado = localizar_profissional_duplicado(c, valor, conselho_profissional, numero_conselho)
        if duplicado:
            conn.close()
            if duplicado['motivo'] == 'registro':
                flash(
                    f"Já existe um profissional com o registro {conselho_profissional}: "
                    f"{numero_conselho}: {duplicado['valor']}.",
                    'warning',
                )
            else:
                flash(f"Já existe um profissional cadastrado com este nome: {duplicado['valor']}.", 'warning')
            return redirect(url_for('admin_catalogos'))

    c.execute(
        '''
        INSERT INTO sugestao_solicitacao
            (tipo, valor, categoria, conselho_profissional, numero_conselho)
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        ''',
        (tipo, valor, ocupacao, conselho_profissional, numero_conselho)
    )
    inseriu = c.rowcount > 0
    conn.commit()
    conn.close()

    rotulo = CATALOGOS_SOLICITANTE[tipo]
    if inseriu:
        flash(f'{rotulo} adicionado(a) com sucesso ao catálogo.', 'success')
    else:
        flash(f'{rotulo} já existe no catálogo.', 'info')
    return redirect(url_for('admin_catalogos'))

@app.route('/profissionais-solicitantes', methods=['POST'])
def adicionar_profissional_solicitante():
    dados = request.get_json(silent=True) or request.form
    nome = (dados.get('nome') or '').strip().upper()
    ocupacao = (dados.get('ocupacao') or '').strip().upper()
    conselho = (dados.get('conselho_profissional') or '').strip().upper()
    numero_conselho = (dados.get('numero_conselho') or '').strip()

    if not nome or not ocupacao or not conselho or not numero_conselho:
        return jsonify({
            'erro': 'Informe nome, ocupação, conselho e número do registro profissional.',
        }), 400

    conn = conectar()
    c = conn.cursor()
    try:
        c.execute(
            "SELECT pg_advisory_xact_lock(hashtext('profissional_solicitante_catalogo'))"
        )
        duplicado = localizar_profissional_duplicado(c, nome, conselho, numero_conselho)
        if duplicado:
            if duplicado['motivo'] == 'registro':
                mensagem = (
                    f"Já existe um profissional com o registro {conselho}: {numero_conselho}: "
                    f"{duplicado['valor']}."
                )
            else:
                mensagem = f"Já existe um profissional cadastrado com este nome: {duplicado['valor']}."
            return jsonify({
                'erro': mensagem,
                'campo': 'registro' if duplicado['motivo'] == 'registro' else 'nome',
                'profissional': duplicado,
            }), 409

        c.execute(
            '''
            INSERT INTO sugestao_solicitacao
                (tipo, valor, categoria, conselho_profissional, numero_conselho)
            VALUES ('profissional_solicitante', %s, %s, %s, %s)
            ''',
            (nome, ocupacao, conselho, numero_conselho),
        )
        conn.commit()
        return jsonify({
            'profissional': {
                'valor': nome,
                'ocupacao': ocupacao,
                'conselho_profissional': conselho,
                'numero_conselho': numero_conselho,
            }
        }), 201
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

@app.route('/admin/catalogo-solicitante/editar', methods=['POST'])
@login_required_admin
def editar_catalogo_solicitante_admin():
    tipo = request.form.get('tipo', '').strip()
    valor_atual = request.form.get('valor_atual', '').strip().upper()
    valor_novo = request.form.get('valor_novo', '').strip().upper()
    ocupacao = request.form.get('ocupacao', '').strip().upper() or None
    conselho_profissional = request.form.get('conselho_profissional', '').strip().upper() or None
    numero_conselho = request.form.get('numero_conselho', '').strip() or None
    if tipo not in CATALOGOS_SOLICITANTE or not valor_atual or not valor_novo:
        flash('Informe o valor atual e o novo valor.', 'warning')
        return redirect(url_for('admin_catalogos'))
    if tipo != 'profissional_solicitante':
        ocupacao = None
        conselho_profissional = None
        numero_conselho = None
    elif not ocupacao:
        flash('Informe a ocupação do profissional.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    try:
        if tipo == 'profissional_solicitante':
            duplicado = localizar_profissional_duplicado(
                c,
                valor_novo,
                conselho_profissional,
                numero_conselho,
                excluir_valor=valor_atual,
            )
            if duplicado:
                if duplicado['motivo'] == 'registro':
                    mensagem = (
                        f"Já existe um profissional com o registro {conselho_profissional}: "
                        f"{numero_conselho}: {duplicado['valor']}."
                    )
                else:
                    mensagem = f"Já existe um profissional cadastrado com este nome: {duplicado['valor']}."
                flash(mensagem, 'warning')
                return redirect(url_for('admin_catalogos'))

            c.execute(
                '''
                UPDATE sugestao_solicitacao
                SET valor = %s, categoria = %s, conselho_profissional = %s, numero_conselho = %s
                WHERE tipo = %s AND valor = %s
                ''',
                (valor_novo, ocupacao, conselho_profissional, numero_conselho, tipo, valor_atual)
            )
        else:
            c.execute(
                'UPDATE sugestao_solicitacao SET valor = %s WHERE tipo = %s AND valor = %s',
                (valor_novo, tipo, valor_atual)
            )
        if c.rowcount == 0:
            flash('Item não encontrado para edição.', 'warning')
        else:
            conn.commit()
            flash('Item atualizado com sucesso.', 'success')
    except Exception:
        conn.rollback()
        flash('Não foi possível atualizar o item. O valor já pode existir no catálogo.', 'warning')
    finally:
        conn.close()
    return redirect(url_for('admin_catalogos'))

@app.route('/admin/catalogo-solicitante/excluir', methods=['POST'])
@login_required_admin
def excluir_catalogo_solicitante_admin():
    tipo = request.form.get('tipo', '').strip()
    valor = request.form.get('valor', '').strip().upper()
    if tipo not in CATALOGOS_SOLICITANTE or not valor:
        flash('Informe o item para excluir.', 'warning')
        return redirect(url_for('admin_catalogos'))

    conn = conectar()
    c = conn.cursor()
    c.execute('DELETE FROM sugestao_solicitacao WHERE tipo = %s AND valor = %s', (tipo, valor))
    removido = c.rowcount > 0
    conn.commit()
    conn.close()

    if removido:
        flash('Item removido do catálogo.', 'success')
    else:
        flash('Item não encontrado.', 'warning')
    return redirect(url_for('admin_catalogos'))

@app.route('/api/buscar_paciente')
def api_buscar_paciente():
    termo = request.args.get('termo', '').strip()
    if len(termo) < 3:
        return jsonify([])

    termo_normalizado = normalizar_documento(termo)

    conn = conectar()
    c = conn.cursor()
    if termo_normalizado:
        c.execute(
            """
            SELECT id, nome, oncologico, nome_mae
            FROM paciente
            WHERE regexp_replace(COALESCE(id, ''), '\\D', '', 'g') LIKE %s
               OR regexp_replace(COALESCE(sus, ''), '\\D', '', 'g') LIKE %s
               OR id ILIKE %s
               OR sus ILIKE %s
               OR nome ILIKE %s
               OR nome_mae ILIKE %s
            ORDER BY nome
            LIMIT 10
            """,
            (f"%{termo_normalizado}%", f"%{termo_normalizado}%", f"%{termo}%", f"%{termo}%", f"%{termo}%", f"%{termo}%")
        )
    else:
        c.execute(
            """
            SELECT id, nome, oncologico, nome_mae
            FROM paciente
            WHERE id ILIKE %s OR sus ILIKE %s OR nome ILIKE %s OR nome_mae ILIKE %s
            ORDER BY nome
            LIMIT 10
            """,
            (f"%{termo}%", f"%{termo}%", f"%{termo}%", f"%{termo}%")
        )
    pacientes = c.fetchall()
    conn.close()

    resultado = [{
        'id': formatar_identificador_paciente(p[0]),
        'nome': p[1],
        'oncologico': bool(p[2]),
        'nome_mae': p[3] or '',
    } for p in pacientes]
    return jsonify(resultado)


@app.route('/api/alertas_urgentes')
def api_alertas_urgentes():
    """Retorna solicitações URGENTE que ainda não foram agendadas (sem unidade realizadora e sem data de realização)."""
    if not usuario_logado():
        return jsonify([])
    conn = conectar()
    c = conn.cursor()
    c.execute(
        f'''
        SELECT s.tipo, s.especialidade, s.data_solicitacao, p.nome, p.id
        FROM solicitacao s
        INNER JOIN paciente p ON p.id = s.paciente_id
        WHERE UPPER(COALESCE(s.status, '')) = 'URGENTE'
          AND (s.data_realizacao IS NULL OR TRIM(COALESCE(s.data_realizacao, '')) = '')
          AND (s.unidade_realizadora IS NULL OR TRIM(COALESCE(s.unidade_realizadora, '')) = '')
          {filtro_setor('s')}
        ORDER BY s.data_solicitacao ASC NULLS LAST, s.data_entrada ASC NULLS LAST
        LIMIT 30
        '''
    )
    rows = c.fetchall()
    conn.close()
    resultado = []
    for row in rows:
        tipo, especialidade, data_sol, nome_paciente, paciente_id = row
        data_fmt = ''
        if data_sol:
            try:
                data_fmt = datetime.strptime(str(data_sol).strip(), '%Y-%m-%d').strftime('%d/%m/%Y')
            except Exception:
                data_fmt = str(data_sol)
        rotulo = tipo.capitalize() if tipo else 'Solicitação'
        resultado.append({
            'texto': f'{rotulo} em {especialidade} — {data_fmt}',
            'paciente': nome_paciente or '',
            'data': data_fmt,
            'paciente_id': paciente_id or '',
        })
    return jsonify(resultado)

@app.route('/api/verificar_paciente_existente')
def api_verificar_paciente_existente():
    cpf = normalizar_documento(request.args.get('cpf', '').strip())
    sus = normalizar_documento(request.args.get('sus', '').strip())

    paciente = buscar_paciente_existente_por_documentos(cpf=cpf, sus=sus)

    if not paciente:
        return jsonify({'existe': False})

    return jsonify({
        'existe': True,
        'id': formatar_identificador_paciente(paciente[0]),
        'nome': paciente[1],
    })

@app.route('/api/sugestoes_endereco')
def api_sugestoes_endereco():
    campo = request.args.get('campo', '').strip()
    termo = request.args.get('termo', '').strip()

    if campo not in ('rua', 'bairro'):
        return jsonify([])

    if len(termo) < 1:
        return jsonify([])

    conn = conectar()
    c = conn.cursor()
    c.execute(
        '''
        SELECT DISTINCT valor
        FROM sugestao_endereco
        WHERE tipo = %s
          AND valor ILIKE %s
        ORDER BY valor
        LIMIT 10
        ''',
        (campo, f'%{termo}%')
    )
    resultados = c.fetchall()
    conn.close()

    return jsonify([r[0] for r in resultados if r and r[0]])

@app.route('/api/sugestoes_solicitacao')
def api_sugestoes_solicitacao():
    campo = request.args.get('campo', '').strip()
    termo = request.args.get('termo', '').strip()

    if campo not in ('especialidade', 'unidade_realizadora'):
        return jsonify([])

    conn = conectar()
    c = conn.cursor()

    if campo == 'especialidade':
        if len(termo) < 1:
            conn.close()
            return jsonify([])

        categoria = request.args.get('categoria', '').strip().upper()
        filtro = f'%{termo}%'
        query = '''
            SELECT DISTINCT TRIM(valor) AS valor
            FROM sugestao_solicitacao
            WHERE tipo = 'especialidade'
              AND TRIM(valor) <> ''
              AND valor ILIKE %s
        '''
        params = [filtro]
        if categoria in ('CONSULTA', 'EXAME', 'CIRURGIA', 'PROCEDIMENTO', 'FISIOTERAPIA'):
            query += '''
              AND (categoria = %s OR categoria IS NULL)
            '''
            params.append(categoria)
        query += '''
            ORDER BY valor
            LIMIT 30
        '''
        c.execute(query, tuple(params))
        resultados_especialidades = c.fetchall()
        conn.close()

        sugestoes_salvas = [
            resultado[0]
            for resultado in resultados_especialidades
            if resultado and resultado[0] and especialidade_permitida(resultado[0])
        ]
        sugestoes = buscar_sigtap_por_termo(termo, limit=30)
        for sugestao in sugestoes_salvas:
            if sugestao not in sugestoes:
                sugestoes.append(sugestao)
            if len(sugestoes) >= 30:
                break
        return jsonify(sugestoes)
    else:
        if len(termo) < 1:
            conn.close()
            return jsonify([])

        c.execute(
            '''
            SELECT DISTINCT TRIM(unidade_realizadora) AS valor
            FROM solicitacao
            WHERE unidade_realizadora IS NOT NULL
              AND TRIM(unidade_realizadora) <> ''
              AND unidade_realizadora ILIKE %s
            ORDER BY valor
            LIMIT 10
            ''',
            (f"%{termo}%",)
        )

    resultados = c.fetchall()
    conn.close()

    return jsonify([r[0] for r in resultados if r and r[0]])

@app.route('/api/alertas_antigos')
def api_alertas_antigos():
    if not usuario_logado():
        return jsonify([])
    conn = conectar()
    c = conn.cursor()
    c.execute(
        f'''
        SELECT s.tipo, s.especialidade, s.data_solicitacao, p.nome, p.id
        FROM solicitacao s
        INNER JOIN paciente p ON p.id = s.paciente_id
        WHERE (s.data_realizacao IS NULL OR TRIM(s.data_realizacao) = '')
          AND s.especialidade IS NOT NULL
          AND TRIM(s.especialidade) <> ''
          {filtro_setor('s')}
        ORDER BY s.data_solicitacao ASC NULLS LAST, s.data_entrada ASC NULLS LAST
        LIMIT 30
        '''
    )
    rows = c.fetchall()
    conn.close()
    resultado = []
    for row in rows:
        tipo, especialidade, data_sol, nome_paciente, paciente_id = row
        data_fmt = ''
        if data_sol:
            try:
                data_fmt = datetime.strptime(str(data_sol).strip(), '%Y-%m-%d').strftime('%d/%m/%Y')
            except Exception:
                data_fmt = str(data_sol)
        rotulo = tipo.capitalize() if tipo else 'Solicitação'
        resultado.append({
            'texto': f'{rotulo} em {especialidade} — {data_fmt}',
            'paciente': nome_paciente or '',
            'data': data_fmt,
            'paciente_id': paciente_id or '',
        })
    return jsonify(resultado)

@app.route('/usuarios', methods=['GET', 'POST'])
@login_required_admin
def usuarios():
    if request.method == 'POST':
        nome = request.form.get('nome', '').strip()
        username = request.form.get('username', '').strip()
        senha = request.form.get('senha', '')
        perfil = request.form.get('perfil', 'OPERADOR').strip().upper()

        if not nome or not username or not senha:
            flash('Preencha nome, usuário e senha.', 'warning')
            return redirect(url_for('usuarios'))

        if perfil not in ('ADMIN', 'OPERADOR', PERFIL_SETOR):
            perfil = 'OPERADOR'

        especialidades_setor = None
        if perfil == PERFIL_SETOR:
            catalogo = set(listar_especialidades())
            escolhidas = [e for e in request.form.getlist('especialidades_permitidas') if e.strip().upper() in {x.upper() for x in catalogo}]
            if not escolhidas:
                flash('Selecione ao menos uma especialidade para o perfil Setor.', 'warning')
                return redirect(url_for('usuarios'))
            especialidades_setor = serializar_especialidades(escolhidas)

        conn = conectar()
        c = conn.cursor()
        c.execute('SELECT id FROM usuario WHERE username = %s', (username,))
        if c.fetchone():
            conn.close()
            flash('Nome de usuário já existe. Use outro.', 'danger')
            return redirect(url_for('usuarios'))

        c.execute(
            'INSERT INTO usuario (nome, username, senha_hash, perfil, ativo, especialidades_permitidas) VALUES (%s, %s, %s, %s, %s, %s)',
            (nome, username, generate_password_hash(senha), perfil, True, especialidades_setor)
        )
        conn.commit()
        conn.close()
        flash('Usuário criado com sucesso!', 'success')
        return redirect(url_for('usuarios'))

    conn = conectar()
    c = conn.cursor()
    c.execute('SELECT id, nome, username, perfil, ativo, criado_em, especialidades_permitidas FROM usuario ORDER BY id DESC')
    lista_usuarios = c.fetchall()
    conn.close()
    return render_template('usuarios.html', usuarios=lista_usuarios, especialidades_catalogo=listar_especialidades())

@app.route('/usuarios/<int:usuario_id>/editar', methods=['GET', 'POST'])
@login_required_admin
def editar_usuario(usuario_id):
    conn = conectar()
    c = conn.cursor()

    if request.method == 'POST':
        c.execute(
            'SELECT id, perfil, ativo FROM usuario WHERE id = %s',
            (usuario_id,)
        )
        usuario_atual = c.fetchone()
        if not usuario_atual:
            conn.close()
            flash('Usuário não encontrado.', 'warning')
            return redirect(url_for('usuarios'))

        nome = request.form.get('nome', '').strip()
        username = request.form.get('username', '').strip()
        senha = request.form.get('senha', '')
        perfil = request.form.get('perfil', '').strip().upper()
        ativo = request.form.get('ativo') == 'on'

        if not nome or not username:
            conn.close()
            flash('Preencha nome e usuário.', 'warning')
            return redirect(url_for('editar_usuario', usuario_id=usuario_id))
        if perfil not in ('ADMIN', 'OPERADOR', PERFIL_SETOR):
            conn.close()
            flash('Selecione um perfil válido.', 'warning')
            return redirect(url_for('editar_usuario', usuario_id=usuario_id))
        if usuario_id == session.get('usuario_id') and (perfil != 'ADMIN' or not ativo):
            conn.close()
            flash('Não é possível alterar o próprio perfil de administrador ou desativar a própria conta.', 'warning')
            return redirect(url_for('editar_usuario', usuario_id=usuario_id))

        especialidades_setor = None
        if perfil == PERFIL_SETOR:
            catalogo = {e.upper() for e in listar_especialidades()}
            escolhidas = [
                e for e in request.form.getlist('especialidades_permitidas')
                if e.strip().upper() in catalogo
            ]
            if not escolhidas:
                conn.close()
                flash('Selecione ao menos uma especialidade para o perfil Setor.', 'warning')
                return redirect(url_for('editar_usuario', usuario_id=usuario_id))
            especialidades_setor = serializar_especialidades(escolhidas)

        c.execute(
            'SELECT id FROM usuario WHERE username = %s AND id <> %s',
            (username, usuario_id)
        )
        if c.fetchone():
            conn.close()
            flash('Nome de usuário já existe. Use outro.', 'danger')
            return redirect(url_for('editar_usuario', usuario_id=usuario_id))

        if usuario_atual[1] == 'ADMIN' and usuario_atual[2] and (perfil != 'ADMIN' or not ativo):
            c.execute(
                'SELECT id FROM usuario WHERE perfil = %s AND ativo = TRUE AND id <> %s LIMIT 1',
                ('ADMIN', usuario_id)
            )
            if not c.fetchone():
                conn.close()
                flash('Não é possível remover ou desativar o último administrador ativo.', 'warning')
                return redirect(url_for('editar_usuario', usuario_id=usuario_id))

        if senha:
            c.execute(
                '''
                UPDATE usuario
                SET nome = %s, username = %s, senha_hash = %s, perfil = %s,
                    ativo = %s, especialidades_permitidas = %s
                WHERE id = %s
                ''',
                (nome, username, generate_password_hash(senha), perfil, ativo, especialidades_setor, usuario_id)
            )
        else:
            c.execute(
                '''
                UPDATE usuario
                SET nome = %s, username = %s, perfil = %s,
                    ativo = %s, especialidades_permitidas = %s
                WHERE id = %s
                ''',
                (nome, username, perfil, ativo, especialidades_setor, usuario_id)
            )
        conn.commit()
        conn.close()
        if usuario_id == session.get('usuario_id'):
            session['usuario_nome'] = nome
            session['usuario_username'] = username
        flash('Usuário atualizado com sucesso!', 'success')
        return redirect(url_for('usuarios'))

    c.execute(
        '''
        SELECT id, nome, username, perfil, ativo, especialidades_permitidas
        FROM usuario WHERE id = %s
        ''',
        (usuario_id,)
    )
    usuario = c.fetchone()
    conn.close()
    if not usuario:
        flash('Usuário não encontrado.', 'warning')
        return redirect(url_for('usuarios'))

    return render_template(
        'editar_usuario.html',
        usuario=usuario,
        especialidades_catalogo=listar_especialidades(),
        especialidades_selecionadas=desserializar_especialidades(usuario[5]),
        usuario_atual_id=session.get('usuario_id'),
    )

@app.route('/usuarios/<int:usuario_id>/excluir', methods=['POST'])
@login_required_admin
def excluir_usuario(usuario_id):
    if usuario_id == session.get('usuario_id'):
        flash('Não é possível excluir a própria conta.', 'warning')
        return redirect(url_for('usuarios'))

    conn = conectar()
    c = conn.cursor()
    c.execute('SELECT id, perfil, ativo FROM usuario WHERE id = %s', (usuario_id,))
    usuario = c.fetchone()
    if not usuario:
        conn.close()
        flash('Usuário não encontrado.', 'warning')
        return redirect(url_for('usuarios'))

    if usuario[1] == 'ADMIN' and usuario[2]:
        c.execute(
            'SELECT id FROM usuario WHERE perfil = %s AND ativo = TRUE AND id <> %s LIMIT 1',
            ('ADMIN', usuario_id)
        )
        if not c.fetchone():
            conn.close()
            flash('Não é possível excluir o último administrador ativo.', 'warning')
            return redirect(url_for('usuarios'))

    c.execute('DELETE FROM usuario WHERE id = %s', (usuario_id,))
    conn.commit()
    conn.close()
    flash('Usuário excluído com sucesso!', 'success')
    return redirect(url_for('usuarios'))

@app.route('/admin/pacientes', methods=['GET', 'POST'])
@login_required_admin
def admin_pacientes():
    conn = conectar()
    c = conn.cursor()
    mensagem = None
    if request.method == 'POST':
        paciente_id = request.form.get('paciente_id')
        if paciente_id:
            # Verifica se o paciente existe
            c.execute('SELECT nome FROM paciente WHERE id = %s', (paciente_id,))
            paciente = c.fetchone()
            if paciente:
                # Remove todas as solicitações do paciente (ou só o paciente, se preferir manter histórico)
                c.execute('DELETE FROM solicitacao WHERE paciente_id = %s', (paciente_id,))
                c.execute('DELETE FROM paciente WHERE id = %s', (paciente_id,))
                conn.commit()
                mensagem = f'Paciente {paciente[0]} excluído com sucesso.'
            else:
                mensagem = 'Paciente não encontrado.'
    c.execute('SELECT id, nome, nascimento FROM paciente ORDER BY nome ASC')
    pacientes = c.fetchall()
    conn.close()
    return render_template('admin_pacientes.html', pacientes=pacientes, mensagem=mensagem)

@app.route('/admin/catalogos')
@login_required_admin
def admin_catalogos():
    return render_template(
        'admin_catalogos.html',
        especialidades=listar_especialidades(full=True),
        ruas=listar_sugestoes_endereco('rua'),
        bairros=listar_sugestoes_endereco('bairro'),
        sistemas_insercao_catalogo=listar_sistemas_insercao_catalogo(),
        catalogos_solicitante=[
            {'tipo': tipo, 'rotulo': rotulo, 'itens': listar_catalogo_solicitante(tipo)}
            for tipo, rotulo in CATALOGOS_SOLICITANTE.items()
        ],
        ocupacoes_catalogo=[i['valor'] for i in listar_catalogo_solicitante('ocupacao')],
    )

# NOTE: Rotas de chat IA removidas (feature desativada)

@app.route('/api/ia_relatorio/<tipo>', methods=['GET'])
def api_ia_relatorio(tipo):
    """Endpoint para gerar dados de relatório"""
    if not usuario_logado():
        return jsonify({'sucesso': False, 'mensagem': 'Não autenticado'}), 401
    
    tipos_validos = ['pacientes', 'solicitacoes', 'especialidades', 'status', 'tendencias']
    
    if tipo not in tipos_validos:
        return jsonify({'sucesso': False, 'mensagem': f'Tipo inválido. Use um de: {tipos_validos}'}), 400
    
    try:
        from ia_utils import executar_query_relatorio
        dados = executar_query_relatorio(tipo)
        return jsonify({'sucesso': True, 'tipo': tipo, 'dados': dados})
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': str(e)}), 500

@app.route('/api/ia_pdf', methods=['POST'])
def api_ia_pdf():
    """Endpoint para gerar PDF do relatório"""
    if not usuario_logado():
        return jsonify({'sucesso': False, 'mensagem': 'Não autenticado'}), 401
    
    try:
        from ia_utils import gerar_relatorio_pdf
        dados = request.get_json()
        titulo = dados.get('titulo', 'Relatório Gerado pela IA').strip()
        conteudo = dados.get('conteudo', '').strip()
        
        if not conteudo:
            return jsonify({'sucesso': False, 'mensagem': 'Conteúdo vazio'}), 400
        
        resultado = gerar_relatorio_pdf(titulo, conteudo)
        return jsonify(resultado)
    
    except Exception as e:
        return jsonify({'sucesso': False, 'mensagem': str(e)}), 500

@app.route('/relatorio_ia/<arquivo>')
def download_relatorio_ia(arquivo):
    """Download do relatório PDF gerado"""
    if not usuario_logado():
        return redirect(url_for('login'))
    
    try:
        caminho = os.path.join('static', 'relatorios', arquivo)
        if not os.path.exists(caminho):
            return 'Arquivo não encontrado', 404
        
        return redirect(f'/static/relatorios/{arquivo}')
    except Exception as e:
        return f'Erro: {str(e)}', 500

# ======================== FIM ROTAS DE IA ========================

with app.app_context():
    criar_tabelas()
    garantir_usuario_admin()

if __name__ == '__main__':
    app.run(debug=True)
