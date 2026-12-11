from io import BytesIO
from unittest.mock import MagicMock, patch

from pypdf import PdfReader

from app import app as flask_app, gerar_pdf_ficha_solicitacao


SOLICITACAO = (
    42,
    '12345678909',
    'ANA TESTE',
    '1990-02-01',
    '123456789012345',
    'FEMININO',
    '2026-01-10',
    '2026-01-11',
    '2026-01-11',
    'DRA. MARIA',
    'MÉDICA | CRM: 123',
    'UBS CENTRAL',
    'CONSULTA',
    'CARDIOLOGIA',
    'CONSULTA CARDIOLÓGICA',
    'Dor no peito persistente',
    'SIM',
    'URGENTE',
    '2026-02-10',
    'I10',
    'COPIRN',
    None,
    None,
    None,
    None,
    None,
    1,
    7,
    'OPERADOR TESTE',
)


def _client(perfil='ADMIN'):
    client = flask_app.test_client()
    with client.session_transaction() as session:
        session['usuario_id'] = 1
        session['usuario_perfil'] = perfil
    return client


def test_historico_do_paciente_exibe_link_para_visualizar_solicitacao():
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = ('12345678909', 'ANA TESTE', '1990-02-01')
    cursor.fetchall.return_value = [(
        42,
        '2026-01-10',
        '2026-01-11',
        'CONSULTA',
        'CARDIOLOGIA',
        'SIM',
        'URGENTE',
        None,
        None,
        None,
        None,
        1,
    )]

    with patch('app.conectar', return_value=connection), \
         patch('app.resolver_id_paciente', return_value='12345678909'):
        response = _client().get('/paciente/12345678909')

    assert response.status_code == 200
    assert b'/solicitacao/42/visualizar' in response.data
    assert b'>Visualizar</a>' in response.data


def test_visualizar_solicitacao_retorna_pdf_com_dados_do_formulario():
    connection = MagicMock()
    connection.cursor.return_value.fetchone.return_value = SOLICITACAO

    with patch('app.conectar', return_value=connection):
        response = _client().get('/solicitacao/42/visualizar')

    assert response.status_code == 200
    assert response.mimetype == 'application/pdf'
    assert response.headers['Content-Disposition'] == 'inline; filename="solicitacao_42.pdf"'

    reader = PdfReader(BytesIO(response.data))
    texto = '\n'.join(page.extract_text() or '' for page in reader.pages)
    for valor in (
        'Ficha da Solicitação #42',
        'ANA TESTE',
        'DRA. MARIA',
        'UBS CENTRAL',
        'CARDIOLOGIA',
        'Quantidade no grupo',
        'Dor no peito persistente',
        'URGENTE',
        'Criado por: OPERADOR TESTE (ID 7)',
    ):
        assert valor in texto


def test_ficha_pdf_divide_resumo_clinico_extenso_em_paginas():
    nomes_campos = (
        'id', 'paciente_id', 'paciente_nome', 'paciente_nascimento', 'paciente_sus',
        'paciente_sexo', 'data_solicitacao', 'data_entrada', 'data_insercao',
        'profissional_solicitante', 'ocupacao', 'unidade_solicitante', 'tipo',
        'especialidade', 'descricao', 'resumo_clinico', 'prioridade', 'status',
        'data_retorno', 'cid', 'sistema_insercao', 'encaminhamento',
        'data_realizacao', 'unidade_realizadora', 'conclusao', 'financiamento',
        'quantidade_solicitacoes', 'criador_usuario_id', 'criador_nome',
    )
    dados = dict(zip(nomes_campos, SOLICITACAO))
    dados['resumo_clinico'] = 'Dor persistente. ' * 1200

    reader = PdfReader(BytesIO(gerar_pdf_ficha_solicitacao(dados)))

    assert len(reader.pages) > 1
    assert 'Dor persistente' in '\n'.join(page.extract_text() or '' for page in reader.pages)


def test_perfil_setor_nao_visualiza_solicitacao_de_especialidade_bloqueada():
    connection = MagicMock()
    connection.cursor.return_value.fetchone.return_value = SOLICITACAO

    with patch('app.conectar', return_value=connection), \
         patch('app.especialidade_permitida', return_value=False):
        response = _client('SETOR').get('/solicitacao/42/visualizar')

    assert response.status_code == 302
    assert response.headers['Location'] == '/paciente/12345678909'
