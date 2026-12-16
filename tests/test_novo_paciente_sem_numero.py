import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from app import app as flask_app


def test_novo_paciente_salva_endereco_com_sem_numero():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'ADMIN'

    fake_conn = MagicMock()
    fake_cursor = fake_conn.cursor.return_value
    fake_cursor.execute.return_value = None
    fake_conn.commit.return_value = None
    fake_conn.close.return_value = None

    with patch('app.conectar', return_value=fake_conn), \
         patch('app.buscar_paciente_existente_por_documentos', return_value=None), \
         patch('app.listar_sugestoes_endereco', side_effect=lambda tipo: []), \
         patch('app.apenas_admin', return_value=True):
        response = client.post('/novo_paciente', data={
            'cpf': '12345678909',
            'sus': '123456789012345',
            'nome': 'JOAO DA SILVA',
            'nome_mae': 'MARIA DA SILVA',
            'nome_pai': 'JOSE DA SILVA',
            'nascimento': '01/01/2000',
            'sexo': 'FEMININO',
            'telefone': '999999999',
            'hipertensao': 'on',
            'diabetes': 'on',
            'rua': 'RUA DAS FLORES',
            'numero': '',
            'bairro': 'CENTRO',
            'sem_numero': 'on',
        }, follow_redirects=False)

    assert response.status_code == 302
    insert_args = fake_cursor.execute.call_args_list[0].args
    assert insert_args[1][4] == 'RUA DAS FLORES, S/N, BAIRRO CENTRO'
    assert insert_args[1][7] == 'FEMININO'
    assert insert_args[1][8:10] == (True, True)
    assert insert_args[1][-2:] == ('MARIA DA SILVA', 'JOSE DA SILVA')


def test_novo_paciente_aceita_nome_da_mae_e_pai_desconhecidos():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'ADMIN'

    fake_conn = MagicMock()
    fake_cursor = fake_conn.cursor.return_value

    with patch('app.conectar', return_value=fake_conn), \
         patch('app.buscar_paciente_existente_por_documentos', return_value=None), \
         patch('app.listar_sugestoes_endereco', side_effect=lambda tipo: []), \
         patch('app.apenas_admin', return_value=True):
        response = client.post('/novo_paciente', data={
            'cpf': '12345678909',
            'sus': '123456789012345',
            'nome': 'JOAO DA SILVA',
            'nome_mae_desconhecido': 'on',
            'nome_pai_desconhecido': 'on',
            'nascimento': '01/01/2000',
            'sexo': 'MASCULINO',
            'telefone': '999999999',
            'rua': 'RUA DAS FLORES',
            'numero': '1',
            'bairro': 'CENTRO',
        }, follow_redirects=False)

    assert response.status_code == 302
    insert_args = fake_cursor.execute.call_args_list[0].args
    assert insert_args[1][7] == 'MASCULINO'
    assert insert_args[1][8:10] == (False, False)
    assert insert_args[1][-2:] == ('DESCONHECIDO', 'DESCONHECIDO')


def test_operador_pode_cadastrar_paciente_com_nova_rua_e_bairro():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'OPERADOR'

    fake_conn = MagicMock()
    fake_cursor = fake_conn.cursor.return_value
    with patch('app.conectar', return_value=fake_conn), \
         patch('app.buscar_paciente_existente_por_documentos', return_value=None), \
         patch('app.listar_sugestoes_endereco', side_effect=lambda tipo: []):
        response = client.post('/novo_paciente', data={
            'cpf': '12345678909',
            'sus': '123456789012345',
            'nome': 'JOAO DA SILVA',
            'nome_mae': 'MARIA DA SILVA',
            'nome_pai': 'JOSE DA SILVA',
            'nascimento': '01/01/2000',
            'sexo': 'FEMININO',
            'telefone': '999999999',
            'rua': 'RUA NOVA',
            'numero': '1',
            'bairro': 'BAIRRO NOVO',
        }, follow_redirects=False)

    assert response.status_code == 302
    sugestoes_salvas = [
        chamada.args[1]
        for chamada in fake_cursor.execute.call_args_list
        if chamada.args[0].startswith('INSERT INTO sugestao_endereco')
    ]
    assert ('rua', 'RUA NOVA') in sugestoes_salvas
    assert ('bairro', 'BAIRRO NOVO') in sugestoes_salvas


def test_novo_paciente_mantem_opcoes_existentes_de_ruas_e_bairros():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'OPERADOR'

    with patch('app.listar_sugestoes_endereco', side_effect=lambda tipo: {
        'rua': ['RUA EXISTENTE'],
        'bairro': ['BAIRRO EXISTENTE'],
    }[tipo]):
        response = client.get('/novo_paciente')

    assert response.status_code == 200
    assert b'<datalist id="ruas-sugestoes">' in response.data
    assert b'<option value="RUA EXISTENTE"></option>' in response.data
    assert b'<datalist id="bairros-sugestoes">' in response.data
    assert b'<option value="BAIRRO EXISTENTE"></option>' in response.data


def test_novo_paciente_rejeita_sexo_invalido():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'ADMIN'

    with patch('app.listar_sugestoes_endereco', side_effect=lambda tipo: []):
        response = client.post('/novo_paciente', data={
            'cpf': '12345678909',
            'sus': '123456789012345',
            'nome': 'JOAO DA SILVA',
            'nome_mae': 'MARIA DA SILVA',
            'nome_pai': 'JOSE DA SILVA',
            'nascimento': '01/01/2000',
            'sexo': 'INVALIDO',
            'telefone': '999999999',
            'rua': 'RUA DAS FLORES',
            'numero': '1',
            'bairro': 'CENTRO',
        }, follow_redirects=False)

    assert response.status_code == 200
    assert 'Selecione uma opção válida para o sexo do paciente.'.encode() in response.data
    html = response.data.decode()
    assert html.index('id="nascimento"') < html.index('id="sexo"') < html.index('id="telefone"')
    for opcao in ('FEMININO', 'MASCULINO', 'OUTRO'):
        assert f'>{opcao}</option>'.encode() in response.data
