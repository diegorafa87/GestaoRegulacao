from unittest.mock import MagicMock, patch

from app import app as flask_app


def test_solicitacao_nao_concluida_exibe_quem_criou():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'ADMIN'

    fake_conn = MagicMock()
    fake_conn.cursor.return_value.fetchone.side_effect = [
        ('12345678909', None),
        (
            42,
            '12345678909',
            '2026-10-01',
            '2026-10-02',
            'CONSULTA',
            'CARDIOLOGIA',
            'SIM',
            'URGENTE',
            None,
            None,
            None,
            None,
            'ADMIN TESTE',
            1,
        ),
    ]

    with patch('app.conectar', return_value=fake_conn), \
         patch('app.resolver_id_paciente', return_value='12345678909'):
        response = client.get('/solicitacao/42/editar')

    assert response.status_code == 200
    assert b'Criada por: <strong>ADMIN TESTE</strong>' in response.data
    assert b'(ID 1)' in response.data


def test_editar_dados_da_solicitacao_exibe_quem_criou():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'ADMIN'

    fake_conn = MagicMock()
    fake_conn.cursor.return_value.fetchone.return_value = (
        42,
        '12345678909',
        '2026-10-01',
        '2026-10-02',
        'SIM',
        'URGENTE',
        'Dor no peito',
        None,
        'DRA. MARIA',
        'MÉDICA',
        'UBS CENTRAL',
        'ADMIN TESTE',
        1,
    )

    with patch('app.conectar', return_value=fake_conn), \
         patch('app.resolver_id_paciente', return_value='12345678909'), \
         patch('app.listar_catalogo_solicitante', return_value=[]):
        response = client.get('/solicitacao/42/editar-dados')

    assert response.status_code == 200
    assert b'Criada por: <strong>ADMIN TESTE</strong>' in response.data
    assert b'(ID 1)' in response.data


def test_concluir_solicitacao_usa_id_do_paciente_sem_abrir_outra_conexao():
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        sess['usuario_id'] = 1
        sess['usuario_perfil'] = 'ADMIN'

    fake_conn = MagicMock()
    fake_cursor = fake_conn.cursor.return_value
    fake_cursor.fetchone.side_effect = [
        ('12345678909', None),
        ('12345678909', '2026-10-01', 'CONSULTA', 'CARDIOLOGIA'),
        None,
    ]

    with patch('app.conectar', return_value=fake_conn) as conectar, \
         patch('app.resolver_id_paciente', side_effect=AssertionError('não deveria consultar novamente')):
        response = client.post('/solicitacao/42/editar', data={
            'data_realizacao': '14/10/2026',
            'unidade_realizadora': 'HOSPITAL MUNICIPAL',
            'financiamento': 'SUS',
            'conclusao': 'PRESENTE',
        }, follow_redirects=False)

    assert response.status_code == 302
    assert response.headers['Location'].endswith('/paciente/12345678909')
    conectar.assert_called_once()
    fake_conn.commit.assert_called_once()
    fake_conn.close.assert_called_once()
