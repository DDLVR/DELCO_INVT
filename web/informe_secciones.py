# coding: utf-8
"""Informe MoreApp por secciones: cada foto junto al dato que respalda, sin repetidos ni vacíos.

Los nombres y las parejas foto/dato salen de la definición de cada formulario en MoreApp
(ahí ``foto1111`` se llama «Medidor activo lectura de respaldo»). Un formulario que no esté
en la lista se ordena por parecido de nombres. Solo lee: no guarda nada.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Set

VACIOS = {
    '', '-', '--', '.', '—', 'n/a', 'na', 'n.a', 'n/s', 's/i', 's/n', 'null', 'none', 'no aplica',
    'no suministra', 'sin dato', 'sin datos', '+56',
}

# Claves internas o de envío de copias: solo se ven en la información completa del administrador.
OCULTOS = {
    'nUnico', 'expr1008', 'expr_1008', 'KR', 'RANKING', 'nSuministro', 'estatus', 'verificacionesFotografias',
    'email1', 'email2', 'correoAsistente', 'enviarCopiaA', 'emailAlternativo', 'texto1', 'calculation', 'calculation1',
}

# Adjuntos de texto (curvas y lecturas descargadas): botones Ver y Descargar, no foto.
ARCHIVOS = {'file', 'displayOT1'}

ETIQUETAS = {
    # Visita
    'fotoFachada': 'Fachada', 'fachada': 'Fachada', 'evidencia1': 'Evidencia 1', 'evidencia2': 'Evidencia 2',
    'fotoDeSeguridadEPP': 'Seguridad (EPP)', 'fotoDeSeguridad': 'Seguridad',
    'panoramicaDelEmpalme': 'Panorámica del empalme', 'fotoEmpalme': 'Empalme',
    'photo': 'Foto adicional', 'photo1': 'Foto adicional', 'photo2': 'Foto adicional',
    'esteFormularioEsUnaCorreccion': '¿Es una corrección?', 'Tipo_de_Formulario': 'Tipo de formulario',
    'tipoServicio': 'Tipo de servicio', 'motivoDeVisita': 'Motivo de la visita',
    'fechaDeLaVisita': 'Fecha de la visita', 'fechaDeInspeccion': 'Fecha de la inspección',
    'fechaDeDescarga': 'Fecha de la descarga', 'datetime': 'Fecha y hora', 'date': 'Fecha',
    'fechaAtencin': 'Fecha de atención', 'fECHAYHORALLEGADA': 'Hora de llegada', 'fECHAYHORASALIDA': 'Hora de salida',
    'Técnico_Responsable': 'Técnico responsable', 'tecnicoResponsable': 'Técnico responsable',
    'tcnicoResponsable': 'Técnico responsable', 'tECNICORESPONSABLE': 'Técnico responsable',
    'Técnico_asistente': 'Técnico asistente', 'tecnicoAsistente': 'Técnico asistente',
    'tcnicoAsistente': 'Técnico asistente', 'segundoTecnico': 'Técnico asistente',
    'tcnicoAuxiliar': 'Técnico asistente', 'tcnicosInspector': 'Técnico inspector', 'realizadoPor': 'Realizado por',
    'nombreDelContacto': 'Contacto', 'telefono': 'Teléfono', 'telfono': 'Teléfono', 'correo': 'Correo',
    'emailCliente': 'Correo del cliente', 'nombreQuienAutoriza': 'Contacto en terreno',
    'nombreDeQuienAutoriza': 'Autoriza', 'nombreDeLaPersonaQueAutorizaCambio': 'Autoriza el cambio',
    'nombreDeQuienAtiende': 'Nombre de quien atiende', 'tipoDeVivienda': 'Tipo de vivienda',
    'observacion': 'Observación', 'observacin': 'Observación', 'observacion1': 'Observación', 'observacinDelTrabajo': 'Observación',
    'conclusinDelTrabajo': 'Conclusión del trabajo', 'lookup': 'Conclusión', 'nota': 'Nota del técnico',
    'comentariosTcnicos': 'Comentarios técnicos', 'ubicacin': 'Ubicación',
    'clienteTieneConsumoDeEnergiaNoRegistrado': '¿Consumo de energía no registrado?',
    'clienteTieneConsumoDeEnergiaNORegistrado': '¿Consumo de energía no registrado?',
    'Tipo_de_Incidencia': 'Tipo de incidencia', 'tipoDeIncidencia': 'Tipo de incidencia',
    'Diagnostico_Mantenimiento': 'Diagnóstico', 'diagnostico': 'Diagnóstico',
    'Trabajo_Realizado_Mantenimiento': 'Trabajo realizado', 'trabajoPrincipal': 'Trabajo realizado',
    # Medidor
    'caratulaDeMedidor': 'Carátula del medidor encontrado',
    'numeroDeMedidorEncontradoActivo': 'Medidor encontrado', 'numeroDeMedidorEncontrado': 'Medidor encontrado',
    'marcaDelMedidorEncontrado': 'Marca del medidor encontrado', 'numMedidor': 'Medidor',
    'lecturaMedidorActivo': 'Lectura activo', 'lecturaMedidorEncontrado': 'Lectura activo',
    'medidorActivoLecturaDeRespaldo': 'Lectura del medidor activo',
    'numeroDeMedidorReactivo': 'Medidor reactivo', 'lecturaDeMedidorReactivo': 'Lectura reactivo',
    'medidorReactivoLecturaRespaldo': 'Lectura del medidor reactivo',
    'demandaHoraPuntaEnKwDmHp': 'Demanda hora punta (kW)', 'demandaHoraPuntaEnKwDMHP': 'Demanda hora punta (kW)',
    'demandaHoraPuntaFotoRespaldo': 'Demanda hora punta',
    'demandaFueraPuntaEnKwDmFp': 'Demanda fuera de punta (kW)', 'demandaFueraPuntaEnKwDMFP': 'Demanda fuera de punta (kW)',
    'demandaFueraPuntaFotoRespaldo': 'Demanda fuera de punta',
    'multiploDeLectura': 'Múltiplo de lectura', 'mltiploDeLectura': 'Múltiplo de lectura',
    'DatosDelMedidorCoincidenDatosDeLaBaseYLosDelMedidorEnTerreno': '¿Datos del medidor coinciden con la base?',
    'datosDelMedidorSonCorrectos': '¿Datos del medidor correctos?',
    'SeRealizoUnCambioFisicoDeMedidorEnEstaVisita': '¿Se cambió el medidor?',
    'numeroDeMedidorDejado': 'Medidor dejado', 'marcaDeMedidorDejado': 'Marca del medidor dejado',
    'marcaDeMedidorDejado1': 'Marca del medidor dejado', 'fotoMedidorCaratulaDejado': 'Carátula del medidor dejado',
    'diagramaFasorialDelMedidorDejado': 'Diagrama fasorial', 'cableadoDejado': 'Cableado dejado',
    'fotoLecturaOFachadaSiEnIncidencia': 'Lectura (o fachada si es incidencia)', 'displayOT1': 'Display o T1',
    'file': 'Curva de datos', 'formatoCsv': '¿Formato CSV?',
    # Módem y telemetría
    'telemetriaEncontrada': 'Telemetría encontrada', 'numeroDeModemEncontrado': 'Módem encontrado',
    'ConOSinSimCard': '¿El módem encontrado tenía SIM?', 'numeroModemDejado': 'Módem dejado',
    'equipoDeComunicacionMarcaDeModemDejado': 'Marca del módem dejado', 'marcaDeModemDejado': 'Marca del módem dejado',
    'fotoDeNumeroModemDejado': 'Número del módem dejado', 'numeroDeModemDejado': 'Número del módem dejado',
    'fotoEvidenciaNumeroDeModem': 'Número del módem dejado', 'fotoDeTelemetriaDejada': 'Telemetría dejada',
    'fotoDeTelemetraDejada': 'Telemetría dejada', 'condicionDeTelemetriaDejado': 'Condición de la telemetría dejada',
    'accionRealizadaSobreSimCard': 'Qué se hizo con la SIM', 'ingreseElNumeroDeLaSimCardRetirada': 'SIM retirada',
    'iPDejada': 'IP dejada', 'puertoDejado': 'Puerto dejado', 'fotoEvidenciaIpConectada': 'IP conectada',
    'fotoDeInstalacionDeAntena': 'Instalación de antena', 'fotoDeInstalacinDeAntena': 'Instalación de antena',
    'panoramicaDondeSalgaLaAntena': 'Panorámica con la antena',
    'configuracionDeModemPotenciaDeSenalEvidenciaCalidadSenal': 'Calidad de señal',
    'evidenciaDeLaCalidadDeSeal': 'Calidad de señal',
    'pruebaDeDescargaDeDatosEvidenciaDescargaDeDatos': 'Descarga de datos',
    'evidenciaDeDescargaDeDatos': 'Descarga de datos', 'fotoEvidenciaLecturaRemota': 'Lectura remota',
    # Cambio de medidor NAN
    'resultadoDeVicita': 'Resultado de la visita', 'fotografiaCaratualaDeMedidorKwh': 'Medidor activo (kWh)',
    'lecturaActivaKwh': 'Lectura activa (kWh)', 'fotografiaCaratualaDeMedidorKvarh': 'Medidor reactivo (kVArh)',
    'lecturaReactivaKvarh': 'Lectura reactiva (kVArh)', 'caratulaMedidorNuevo': 'Carátula del medidor nuevo',
    'lecturaActivaKwh1': 'Lectura del medidor nuevo (kWh)', 'numeroDeMedidor': 'Medidor nuevo',
    'marca': 'Marca', 'modelo': 'Modelo',
    # Inspección
    'radio': 'Solicitud', 'estadoDeLaInspeccin': 'Estado de la inspección',
    'numeroDeMedidorEsElCorrecto': '¿El número de medidor es correcto?',
    'siEsNODigitarNumeroCorrecto': 'Número correcto informado',
    'versinDeProtocoloPLC': 'Versión PLC del medidor', 'versinDeComunicacinDelProyecto': 'Versión del proyecto',
    'lecturaTotal': 'Lectura total', 'lecturaTotal1': 'Lectura total', 'lecturaT1': 'Lectura T1',
    'lecturaT11': 'Lectura T1', 'lecturaT2': 'Lectura T2', 'lecturaT21': 'Lectura T2', 'lecturaT3': 'Lectura T3',
    'lecturaT31': 'Lectura T3', 'comunicacinPLCConCaptor': 'Comunicación PLC con captor',
    'evidenciaDelFuncionamiento': 'Evidencia del funcionamiento', 'esNecesarioCambiarMedidor': '¿Hay que cambiar el medidor?',
    'marcaDelMedidorNuevo': 'Marca del medidor nuevo', 'numeroDeSerieDeMedidorNuevo': 'Medidor nuevo',
    'medidorNuevo': 'Medidor nuevo',
    # Verificación
    'fotografaDeEmpalme': 'Empalme', 'fotografaDePlacaCaracterstica': 'Placa característica',
    'lecturaDeMedidor': 'Lectura del medidor', 'fotografaDeInstrumentoPlenaCarga': 'Instrumento a plena carga',
    'errorPlena': 'Error a plena carga', 'fotografaInstrumentEnDecimaCarga': 'Instrumento a décima carga',
    'errorEnDecima': 'Error a décima carga', 'seRequiereCambioDeMedidor': '¿Requiere cambio de medidor?',
    'lecturaDeRetiro': 'Lectura de retiro', 'lecturaDeInstalacin': 'Lectura de instalación',
    'noSePudoVerificarMedidorPor': 'No se pudo verificar por', 'coordinacinDeTrabajo': 'Coordinación de trabajo',
    # Reposición
    'tipoDeRed': 'Tipo de red', 'estadoDeLaVisita': 'Estado de la visita', 'estadoDelSuministro': 'Estado del suministro',
    'comoSeEncontroAlambrado': 'Cómo se encontró el alambrado', 'alambradoEcontrado': 'Alambrado encontrado',
    'alambradoDejado': 'Alambrado dejado', 'alambradoNormalizado': 'Alambrado normalizado',
    'comoSeDejaSuministro': 'Cómo se deja el suministro', 'repoConInstrumento': 'Reposición con instrumento',
    'derivarADiciplinaDeMercado1': '¿Derivar a disciplina de mercado?',
    # Lectura remota
    'fotoInstalacion': 'Instalación', 'fotoMedidorExistente': 'Medidor existente', 'nDeSerieMedidor': 'Serie del medidor',
    'fotoMedidorNuevo': 'Equipo nuevo instalado', 'fotoTemetraReader': 'Equipo instalado',
    'fotoCapturaSistemaDeLectura': 'Captura del sistema de lectura', 'antenaInstaladaFinal': 'Antena instalada (final)',
    'evidenciaDeSealConAntenaInstalada': 'Señal con antena instalada', 'barcode': 'Serie del equipo nuevo',
    'numeroDeSerieDeDispositivoInstalado': 'Serie del dispositivo instalado',
    'lecturaMedidorRetiradoM3': 'Lectura del medidor retirado (m³)', 'estadoDelMAP': 'Análisis de la inspección',
    'esdoFinal': 'Estado final', 'evidenciaFotogrfica1': 'Evidencia 1', 'evidenciaFotogrfica2': 'Evidencia 2',
    'evidenciaFotogrfica3': 'Evidencia 3', 'subform': 'Instalación y medidor existente',
    'subform1': 'Equipo instalado', 'seal': 'Señal', 'respaldoFotogrficoImprocedencia': 'Respaldo de improcedencia',
    'checklistDeRevisinPorLecturaPegada': 'Checklist por lectura pegada',
    'checklistDeDispositivosSinSeal': 'Checklist de dispositivos sin señal',
    'factibilidadDeInstalacion': 'Factibilidad de instalación',
    # Colector y descargas
    'cP': 'CP', 'numeroDeNORM': 'Número de NORM', 'version': 'Versión', 'tipoProyecto': 'Tipo de proyecto',
    'tipoDeInstalacin': 'Tipo de instalación', 'marcaDeModem': 'Marca del módem encontrado',
    'iPDejada1': 'IP encontrada', 'fotoPanormica': 'Panorámica', 'fotoColecto': 'Colector',
    'fotoComoQuedo': 'Cómo quedó', 'proveedorDeInternet': 'Proveedor de internet',
    'nombreDeAlimentador': 'Alimentador', 'fotoPanormicaDePoste': 'Panorámica del poste',
    'numeroDeSerieDeEquipoCorresponde': '¿La serie del equipo corresponde?', 'tieneModem': '¿Tiene módem?',
    'estatusDeLaDescarga': 'Estado de la descarga', 'fotografaDelEquipWaly': 'Equipo Wally',
    # Verificaciones fotografías
    'fotos': 'Fachada e instalación', 'fotosLecturaEncontradaPatronInstalado': 'Lectura encontrada y patrón',
    'fotosLecturaDespuesDePruebaFotoInforme': 'Lectura después de la prueba e informe',
    'fotosMedidoNuevoInstaladoFotoPapeletaDeCambio': 'Medidor nuevo y papeleta de cambio',
    'fotoInstalacinAntesDePrueba': 'Fachada', 'fotoInstalacionMedidor': 'Instalación del medidor',
    'fotoMedidor': 'Medidor', 'fotoProblemaDetectado': 'Problema detectado', 'cambioDeMedidor': '¿Cambio de medidor?',
    'estadoVerificacin': 'Estado de la verificación', 'buscarEquipoDeVerificacin': 'Equipo de verificación',
}

ETIQUETAS_TELEMETRIA_DELCO = {
    'foto': 'Seguridad (EPP)', 'foto11': 'Panorámica del empalme', 'foto1': 'Empalme',
    'foto111': 'Carátula del medidor encontrado', 'marcaDeMedidorDejado': 'Marca del medidor encontrado',
    'foto1111': 'Lectura del medidor activo', 'foto11111': 'Lectura del medidor reactivo',
    'foto111111': 'Demanda hora punta', 'foto1111111': 'Demanda fuera de punta',
    'foto11111111': 'Telemetría encontrada', 'texto': 'SIM retirada',
}

# (título, ícono, bloques). Bloque = (fotos, datos que respaldan esas fotos), en el orden del formulario.
_VISITA_FOTOS = (
    ('fotoFachada', ''), ('evidencia1', ''), ('evidencia2', ''),
)

_TELEMETRIA_DELCO = (
    ('Visita', 'bi-geo-alt', _VISITA_FOTOS + (
        ('foto', ''), ('foto11', ''), ('foto1', ''),
        ('', 'Fecha Técnico_asistente nombreDeLaPersonaQueAutorizaCambio nombreDelContacto telefono correo '
             'clienteTieneConsumoDeEnergiaNoRegistrado esteFormularioEsUnaCorreccion Tipo_de_Formulario'),
    )),
    ('Medidor encontrado', 'bi-speedometer2', (
        ('foto111', 'numeroDeMedidorEncontradoActivo marcaDeMedidorDejado'),
        ('foto1111', 'lecturaMedidorActivo'),
        ('foto11111', 'numeroDeMedidorReactivo lecturaDeMedidorReactivo'),
        ('foto111111', 'demandaHoraPuntaEnKwDmHp'), ('foto1111111', 'demandaFueraPuntaEnKwDmFp'),
        ('', 'multiploDeLectura DatosDelMedidorCoincidenDatosDeLaBaseYLosDelMedidorEnTerreno '
             'SeRealizoUnCambioFisicoDeMedidorEnEstaVisita'),
    )),
    ('Medidor dejado', 'bi-speedometer', (
        ('fotoMedidorCaratulaDejado', 'numeroDeMedidorDejado marcaDeMedidorDejado1'),
        ('cableadoDejado', ''), ('diagramaFasorialDelMedidorDejado', ''),
    )),
    ('Módem y telemetría', 'bi-router', (
        ('foto11111111', 'numeroDeModemEncontrado ConOSinSimCard'),
        ('fotoDeNumeroModemDejado fotoDeTelemetriaDejada', 'numeroModemDejado equipoDeComunicacionMarcaDeModemDejado'),
        ('fotoEvidenciaIpConectada', 'iPDejada puertoDejado'),
        ('fotoDeInstalacionDeAntena', ''), ('configuracionDeModemPotenciaDeSenalEvidenciaCalidadSenal', ''),
        ('pruebaDeDescargaDeDatosEvidenciaDescargaDeDatos', ''), ('fotoEvidenciaLecturaRemota', ''),
        ('', 'accionRealizadaSobreSimCard texto'),
    )),
)

_MANTENIMIENTO = (
    ('Visita', 'bi-geo-alt', _VISITA_FOTOS + (
        ('fotoDeSeguridadEPP', ''), ('panoramicaDelEmpalme', ''),
        ('', 'fechaDeLaVisita tecnicoAsistente nombreDeQuienAutoriza nombreDelContacto telefono correo '
             'clienteTieneConsumoDeEnergiaNORegistrado'),
    )),
    ('Medidor encontrado', 'bi-speedometer2', (
        ('caratulaDeMedidor', 'numeroDeMedidorEncontrado marcaDelMedidorEncontrado'),
        ('medidorActivoLecturaDeRespaldo', 'lecturaMedidorEncontrado'),
        ('medidorReactivoLecturaRespaldo', 'numeroDeMedidorReactivo lecturaDeMedidorReactivo'),
        ('demandaHoraPuntaFotoRespaldo', 'demandaHoraPuntaEnKwDMHP'),
        ('demandaFueraPuntaFotoRespaldo', 'demandaFueraPuntaEnKwDMFP'),
        ('', 'mltiploDeLectura datosDelMedidorSonCorrectos SeRealizoUnCambioFisicoDeMedidorEnEstaVisita'),
    )),
    ('Medidor dejado', 'bi-speedometer', (
        ('fotoMedidorCaratulaDejado', 'numeroDeMedidorDejado marcaDeMedidorDejado'),
    )),
    ('Módem y telemetría', 'bi-router', (
        ('telemetriaEncontrada', 'numeroDeModemEncontrado'),
        ('numeroDeModemDejado fotoEvidenciaNumeroDeModem', 'numeroModemDejado marcaDeModemDejado'),
        ('fotoDeTelemetraDejada', ''), ('condicionDeTelemetriaDejado', ''),
        ('fotoDeInstalacinDeAntena', ''), ('panoramicaDondeSalgaLaAntena', ''),
        ('evidenciaDeLaCalidadDeSeal', ''), ('evidenciaDeDescargaDeDatos', ''),
        ('', 'iPDejada puertoDejado accionRealizadaSobreSimCard ingreseElNumeroDeLaSimCardRetirada'),
    )),
)

_LECTURA = (
    ('Lectura', 'bi-speedometer2', (
        ('fotoLecturaOFachadaSiEnIncidencia', ''), ('evidencia1', ''), ('evidencia2', ''),
        ('', 'displayOT1 formatoCsv file fechaDeLaVisita nombreDelContacto telefono correo'),
    )),
)

_CAMBIO_NAN = (
    ('Medidor encontrado', 'bi-speedometer2', (
        ('fotografiaCaratualaDeMedidorKwh', 'lecturaActivaKwh'),
        ('fotografiaCaratualaDeMedidorKvarh', 'lecturaReactivaKvarh'),
    )),
    ('Medidor nuevo', 'bi-speedometer', (
        ('caratulaMedidorNuevo', 'numeroDeMedidor marca modelo lecturaActivaKwh1'),
    )),
    ('Visita', 'bi-geo-alt', (
        ('fotoDeSeguridad', ''), ('photo2', ''), ('photo1', ''), ('photo', ''),
        ('', 'fecha resultadoDeVicita nombreQuienAutoriza emailCliente tipoDeVivienda segundoTecnico'),
    )),
)

_INSPECCION = (
    ('Visita', 'bi-geo-alt', (
        ('fotoFachada', ''), ('fotoEmpalme', ''),
        ('', 'radio estadoDeLaInspeccin fechaDeInspeccion tcnicoAsistente'),
    )),
    ('Lecturas del medidor', 'bi-speedometer2', (
        ('lecturaTotal1', 'lecturaTotal'), ('lecturaT11', 'lecturaT1'), ('lecturaT21', 'lecturaT2'),
        ('lecturaT31', 'lecturaT3'),
        ('', 'numeroDeMedidorEsElCorrecto siEsNODigitarNumeroCorrecto'),
    )),
    ('Comunicación', 'bi-broadcast', (
        ('evidenciaDelFuncionamiento', 'comunicacinPLCConCaptor'),
        ('', 'versinDeProtocoloPLC versinDeComunicacinDelProyecto'),
    )),
    ('Medidor nuevo', 'bi-speedometer', (
        ('medidorNuevo', 'numeroDeSerieDeMedidorNuevo marcaDelMedidorNuevo'), ('', 'esNecesarioCambiarMedidor'),
    )),
    ('Fotos adicionales', 'bi-camera', (('photo', ''), ('photo1', ''), ('photo2', ''), ('', 'conclusinDelTrabajo'))),
)

_VERIFICACION_CEN = (
    ('Visita', 'bi-geo-alt', (
        ('fotoFachada', ''), ('fotografaDeEmpalme', ''),
        ('', 'noSePudoVerificarMedidorPor datetime tcnicosInspector nombreDeQuienAtiende telfono correo'),
    )),
    ('Verificación del medidor', 'bi-speedometer2', (
        ('fotografaDePlacaCaracterstica', ''),
        ('fotografaDeInstrumentoPlenaCarga', 'errorPlena'), ('fotografaInstrumentEnDecimaCarga', 'errorEnDecima'),
        ('', 'lecturaDeMedidor lookup seRequiereCambioDeMedidor lecturaDeRetiro'),
    )),
    ('Medidor nuevo', 'bi-speedometer', (
        ('medidorNuevo', 'numeroDeMedidor marca modelo lecturaDeInstalacin'),
    )),
)

_REPOSICION = (
    ('Visita', 'bi-geo-alt', (
        ('fachada', ''), ('foto', ''),
        ('', 'estadoDeLaVisita fechaAtencin tcnicoAuxiliar tipoDeRed numMedidor'),
    )),
    ('Alambrado y suministro', 'bi-plug', (
        ('alambradoEcontrado', 'comoSeEncontroAlambrado'), ('alambradoDejado alambradoNormalizado', ''),
        ('repoConInstrumento', 'comoSeDejaSuministro'), ('otraFoto1', ''), ('otraFoto2', ''),
        ('', 'estadoDelSuministro derivarADiciplinaDeMercado1'),
    )),
)

_LECTURA_REMOTA = (
    ('Instalación y medidor existente', 'bi-speedometer2', (
        ('fotoFachada', ''), ('fotoInstalacion', ''), ('fotoMedidorExistente nDeSerieMedidor', ''),
        ('', 'lecturaMedidorRetiradoM3'),
    )),
    ('Equipo instalado', 'bi-router', (
        ('fotoMedidorNuevo', 'barcode numeroDeSerieDeDispositivoInstalado'), ('fotoTemetraReader', ''),
        ('fotoCapturaSistemaDeLectura', ''), ('antenaInstaladaFinal', ''), ('evidenciaDeSealConAntenaInstalada', ''),
    )),
    ('Visita', 'bi-geo-alt', (
        ('evidenciaFotogrfica1', ''), ('evidenciaFotogrfica2', ''), ('evidenciaFotogrfica3', ''),
        ('', 'tipoServicio motivoDeVisita date fECHAYHORALLEGADA fECHAYHORASALIDA realizadoPor estadoDelMAP '
             'acciones esdoFinal estadoFinal'),
    )),
)

_COLECTOR = (
    ('Fotos del colector', 'bi-camera', (('fotoPanormica', ''), ('fotoColecto', ''), ('fotoComoQuedo', ''))),
    ('Módem', 'bi-router', (
        ('', 'marcaDeModem iPDejada1 marcaDeModemDejado iPDejada proveedorDeInternet'),
    )),
    ('Instalación', 'bi-building', (
        ('', 'direccion comuna cP numeroDeNORM version tipoProyecto tipoDeInstalacin tcnicoAsistente'),
    )),
)

_WALLY = (
    ('Descarga de datos', 'bi-hdd-network', (
        ('fotoPanormicaDePoste', ''), ('fotografaDelEquipWaly', 'numeroDeSerieDeEquipoCorresponde tieneModem'),
        ('', 'estatusDeLaDescarga fechaDeDescarga tcnicoAsistente'),
    )),
)

# Comienzo del nombre del formulario → orden. Gana el primero que calza.
_FORMULARIOS = (
    ('informe de telemetria', _TELEMETRIA_DELCO, ETIQUETAS_TELEMETRIA_DELCO),
    ('mantenimiento telemetria', _MANTENIMIENTO, {}),
    ('cambio medidor nan', _CAMBIO_NAN, {}),
    ('lectura', _LECTURA, {}),
    ('informe lectura remota', _LECTURA_REMOTA, {}),
    ('inspeccion clientes', _INSPECCION, {}),
    ('verificacion de medidores', _VERIFICACION_CEN, {}),
    ('reposicion de suministro', _REPOSICION, {}),
    ('mantenimiento colector', _COLECTOR, {}),
    ('wally', _WALLY, {}),
)

_CAMPOS_CLIENTE = ('cliente', 'cliente1', 'cuenta', 'numCliente')

# Datos que el formulario trae de la base al elegir el cliente.
_BASE_CLIENTE = (
    ('Cliente', 'bi-person', {
        'NROCLIENTE': 'N° de cliente', 'CLIENTE': 'N° de cliente', 'cliente': 'N° de cliente',
        'CUENTA': 'N° de cliente', 'nCuenta': 'N° de cliente',
        'NOMBRE': 'Nombre', 'CLIENTE2': 'Nombre', 'NOMBRECLIENTE': 'Nombre',
        'DIRECCION': 'Dirección', 'DIRECCIONDESUMINISTRO': 'Dirección', 'COMUNA': 'Comuna', 'comuna': 'Comuna',
        'SECTOR': 'Sector', 'descripcionprop': 'Propiedad del medidor', 'TIPOSUMINISTRO': 'Tipo de suministro',
        'NROAPARATO': 'Medidor en la base', 'MEDIDORSC4I': 'Medidor en la base', 'MEDIDOR': 'Medidor en la base',
        'MARCAAPARATO': 'Marca en la base', 'MARCA': 'Marca en la base', 'TIPOMODELO': 'Modelo en la base',
        'orden': 'Orden', 'proyecto': 'Proyecto', 'numeroDelCaso': 'Número del caso',
        'observacionesDeLaSolicitud': 'Solicitud', 'nombreDelContacto': 'Contacto', 'contactoTelefono': 'Teléfono',
        'IPSBT': 'IP / SBT', 'fechaDeAsignacion': 'Fecha de asignación', 'FECULTIMAINST': 'Fecha de instalación',
        'PROPIEDADAPARATO': 'Propiedad del medidor', 'NFABRICA': 'N° de fábrica',
    }),
    ('Empalme y tarifa', 'bi-plug', {
        'CODTARIFA': 'Tarifa', 'POTENCIACONTRATADA': 'Potencia contratada', 'AMPERES': 'Amperes',
        'PROTECCIONEMPALME': 'Protección del empalme', 'TIPOEMPALME': 'Tipo de empalme',
        'PROCESODELECTURA': 'Proceso de lectura', 'FASE': 'Fase',
    }),
)
_BUSQUEDAS_CLIENTE = {'Buscar_cliente', 'clienteParaMantenimiento', 'buscar', 'buscarCliente'}
_CLAVES_CLIENTE = {'NROCLIENTE', 'CLIENTE', 'cliente', 'CUENTA', 'nCuenta'}

# Corrección del administrativo → claves del formulario donde se muestra.
_CORRECCION_EN = {
    'cliente_codigo': _CAMPOS_CLIENTE + ('NROCLIENTE', 'CLIENTE', 'CUENTA', 'nCuenta'),
    'cambio_medidor': ('SeRealizoUnCambioFisicoDeMedidorEnEstaVisita',),
    'medidor_encontrado_numero': ('numeroDeMedidorEncontrado', 'numeroDeMedidorEncontradoActivo'),
    'medidor_activo_numero': ('numeroDeMedidorActivo',),
    'medidor_dejado_numero': ('numeroDeMedidorDejado',),
    'modem_encontrado': ('numeroDeModemEncontrado',),
    'modem_dejado': ('numeroModemDejado',),
    'sim_accion': ('accionRealizadaSobreSimCard',),
    'sim_retirada': ('ingreseElNumeroDeLaSimCardRetirada', 'texto'),
    'ip_dejada': ('iPDejada',),
    'puerto_dejado': ('puertoDejado', 'puerto'),
}

_NOMBRES_PERSONA = {'nombre', 'nombres'}
_PALABRAS_VACIAS = {
    'foto', 'fotos', 'fotografia', 'fotografa', 'imagen', 'evidencia', 'respaldo', 'de', 'del', 'la', 'el', 'los',
    'las', 'en', 'y', 'o', 'a', 'con', 'numero', 'medidor', 'photo', 'image',
}


def _normal(valor: Any) -> str:
    from web.informe_revision import _normal as normal

    return normal(valor)


def _vacio(texto: Any) -> bool:
    return re.sub(r'\s+', ' ', str(texto or '')).strip().casefold() in VACIOS


def _orden_del_formulario(nombre: str):
    texto = _normal(nombre)
    for inicio, secciones, etiquetas in _FORMULARIOS:
        if texto.startswith(inicio):
            return secciones, etiquetas
    return (), {}


def _aplanar(campos: Iterable[Dict[str, Any]], etiquetas: Dict[str, str], padre=None, tipo='campo') -> List[Dict[str, Any]]:
    """Lista plana en el orden del formulario. ``tipo``: campo, base (búsqueda de cliente) o fila (subformulario)."""
    from integraciones.moreapp_respuestas import _es_campo_geo, _limpiar_campo

    salida: List[Dict[str, Any]] = []
    for campo in campos or []:
        clave = str(campo.get('key') or '')
        if _es_campo_geo(campo):
            continue
        limpio = _limpiar_campo(campo)
        etiqueta = etiquetas.get(clave) or ETIQUETAS.get(clave) or limpio['label'] or 'Dato'
        hijos = campo.get('children') or []
        if hijos:
            utiles = [h for h in hijos if h.get('text')]
            propio = len(utiles) == 1 and str(utiles[0].get('key') or '').casefold() in (
                _NOMBRES_PERSONA | {clave.casefold()})
            if propio:
                # {"NOMBRES": "Juan", "id": 3} es el valor del campo, no una sección aparte.
                salida.append(_campo(clave, etiqueta, utiles[0]['text'], [], padre, tipo))
            else:
                salida.extend(_aplanar(hijos, etiquetas, {'clave': clave, 'etiqueta': etiqueta}, 'base'))
        elif not campo.get('rows'):
            salida.append(_campo(clave, etiqueta, limpio['text'], limpio['files'], padre, tipo))
        for fila in campo.get('rows') or []:
            salida.extend(_aplanar(fila, etiquetas, {'clave': clave, 'etiqueta': etiqueta}, 'fila'))
    return salida


def _campo(clave, etiqueta, texto, archivos, padre, tipo) -> Dict[str, Any]:
    return {
        'clave': clave, 'etiqueta': etiqueta, 'valor': '' if _vacio(texto) else str(texto).strip(),
        'archivos': [a for a in archivos or [] if a.get('url')], 'padre': padre, 'tipo': tipo,
        'corregido': False, 'original': '', 'usado': False,
    }


def _poner_correcciones(campos: List[Dict[str, Any]], registro) -> List[Dict[str, Any]]:
    """Marca lo corregido en su lugar. Devuelve las correcciones que no tienen dónde mostrarse."""
    from integraciones.reader import correcciones_del_registro
    from web.informe_revision import ETIQUETAS as ETIQUETAS_CORRECCION

    sueltas = []
    for nombre, detalle in correcciones_del_registro(registro).items():
        valor = str((detalle or {}).get('valor') or '').strip() if isinstance(detalle, dict) else ''
        if not valor:
            continue
        original = str(detalle.get('original') or '').strip()
        destinos = [c for c in campos if c['clave'] in _CORRECCION_EN.get(nombre, ()) and not c['archivos']]
        if not destinos:
            suelta = _campo(nombre, ETIQUETAS_CORRECCION.get(nombre, nombre), valor, [], None, 'campo')
            suelta.update(corregido=True, original=original)
            sueltas.append(suelta)
        for campo in destinos:
            campo.update(valor=valor, corregido=True, original=original)
    return sueltas


def _es_foto(archivo: Dict[str, Any], clave: str, claves_foto: Set[str]) -> bool:
    """MoreApp no siempre dice el tipo: sin pistas de texto o PDF se muestra como foto."""
    if archivo.get('is_image'):
        return True
    if clave in claves_foto:
        return archivo.get('kind') in ('file', 'image')
    return archivo.get('kind') == 'file' and clave not in ARCHIVOS and 'perfil' not in clave.casefold()


def _palabras(campo: Dict[str, Any]) -> Set[str]:
    texto = re.sub(r'([a-z])([A-Z])', r'\1 \2', '%s %s' % (campo['clave'], campo['etiqueta']))
    return {p for p in re.split(r'[^a-z0-9]+', _normal(texto)) if len(p) > 1 and p not in _PALABRAS_VACIAS}


def _parejas_por_nombre(campos: List[Dict[str, Any]], claves_foto: Set[str]):
    """Formulario sin orden definido: cada dato va con la foto cuyo nombre más se le parece."""
    fotos = [c for c in campos if any(_es_foto(a, c['clave'], claves_foto) for a in c['archivos'])]
    datos: Dict[int, List[Dict[str, Any]]] = {}
    for campo in campos:
        if not campo['valor'] or campo['archivos']:
            continue
        propias = _palabras(campo)
        mejor, puntos = None, 0.0
        for foto in fotos:
            comunes = propias & _palabras(foto)
            puntaje = len(comunes) / float(len(propias | _palabras(foto)) or 1)
            if puntaje > puntos:
                mejor, puntos = foto, puntaje
        if mejor is not None and puntos >= 0.5:
            datos.setdefault(id(mejor), []).append(campo)
    return [(foto, datos.get(id(foto), [])) for foto in fotos]


def informe_por_secciones(registro, ya_visto: Optional[Iterable[Any]] = None) -> List[Dict[str, Any]]:
    """[{titulo, icono, bloques: [{fotos, filas}], filas}] con fotos y datos juntos.

    ``ya_visto``: textos que la pantalla muestra arriba (encabezado y «Qué se realizó»).
    """
    from integraciones.moreapp_respuestas import _fotos_locales_registro, respuestas_desde_data

    recibidos = registro.datos_recibidos if isinstance(registro.datos_recibidos, dict) else {}
    data = recibidos.get('data') if isinstance(recibidos.get('data'), dict) else {}
    if not data:
        return []
    orden, etiquetas = _orden_del_formulario(registro.nombre_formulario or '')
    campos = _aplanar(
        respuestas_desde_data(data, fotos_locales=_fotos_locales_registro(registro)), etiquetas)
    campos = [c for c in campos if (c['valor'] or c['archivos']) and c['clave'] not in OCULTOS]
    sueltas = _poner_correcciones(campos, registro)
    claves_foto = {clave for _t, _i, bloques in orden for fotos, _d in bloques for clave in fotos.split()}

    arriba = {_normal(texto) for texto in ya_visto or [] if texto}
    mostrados: Set[str] = set()
    pares: Set[tuple] = set()

    def fila(campo, con_foto=False) -> Optional[Dict[str, Any]]:
        """Fila para mostrar, o None si ese dato ya se ve."""
        campo['usado'] = True
        adjuntos = [a for a in campo['archivos'] if not _es_foto(a, campo['clave'], claves_foto)]
        if not campo['valor'] and not adjuntos:
            return None
        valor = _normal(campo['valor'])
        par = (_normal(campo['etiqueta']), valor)
        if not adjuntos and not campo['corregido']:
            repetido = par in pares
            if not con_foto and len(valor) >= 4:
                repetido = repetido or valor in arriba
                # Lo que viene de la base solo aporta si es distinto a lo escrito en terreno.
                repetido = repetido or (campo['tipo'] == 'base' and valor in mostrados)
            if repetido:
                return None
        elif par in pares and not adjuntos:
            return None
        pares.add(par)
        if valor:
            mostrados.add(valor)
        return {
            'etiqueta': campo['etiqueta'], 'valor': campo['valor'], 'corregido': campo['corregido'],
            'original': campo['original'], 'archivos': adjuntos,
        }

    def fotos_de(campo) -> List[Dict[str, Any]]:
        fotos = [a for a in campo['archivos'] if _es_foto(a, campo['clave'], claves_foto)]
        return [dict(archivo, titulo=campo['etiqueta'] + (' %d' % n if len(fotos) > 1 else ''))
                for n, archivo in enumerate(fotos, 1)]

    def bloque(campos_foto, campos_dato) -> Optional[Dict[str, Any]]:
        # Un campo previsto como dato puede traer foto, y al revés: se muestra lo que venga.
        todos = list(campos_foto) + list(campos_dato)
        fotos = [foto for campo in todos for foto in fotos_de(campo)]
        filas = [f for f in (fila(c, con_foto=bool(fotos)) for c in todos) if f]
        if not fotos and not filas:
            return None
        dato = ' · '.join('%s: %s' % (f['etiqueta'], f['valor']) for f in filas if f['valor'])
        for foto in fotos:
            foto['dato'] = dato
        return {'fotos': fotos, 'filas': filas}

    secciones: List[Dict[str, Any]] = []

    def agregar(titulo, icono, bloques=(), filas=()):
        con_foto = [b for b in bloques if b and b['fotos']]
        sin_foto = [f for b in bloques if b and not b['fotos'] for f in b['filas']]
        filas = sin_foto + [f for f in filas if f]
        if con_foto or filas:
            secciones.append({'titulo': titulo, 'icono': icono, 'bloques': con_foto, 'filas': filas})

    def tomar(claves):
        return [c for clave in claves.split() for c in campos
                if c['clave'] == clave and c['tipo'] != 'base' and not c['usado']]

    for titulo, icono, bloques in orden:
        agregar(titulo, icono, [bloque(tomar(fotos), tomar(datos)) for fotos, datos in bloques])

    if not orden:
        directos = [c for c in campos if c['tipo'] == 'campo' and c['clave'] not in _CAMPOS_CLIENTE]
        parejas = [bloque([foto], datos) for foto, datos in _parejas_por_nombre(directos, claves_foto)]
        agregar('Fotos y respuestas', 'bi-camera', parejas, [fila(c) for c in directos if not c['usado']])

    # Datos del cliente: lo escrito primero y después lo que trae la base.
    base = [c for c in campos if c['tipo'] == 'base']
    padres_cliente = _BUSQUEDAS_CLIENTE | {c['padre']['clave'] for c in base if c['clave'] in _CLAVES_CLIENTE}
    de_cliente = [c for c in base if c['padre']['clave'] in padres_cliente]
    escritos = [c for c in campos if c['tipo'] == 'campo' and c['clave'] in _CAMPOS_CLIENTE and not c['usado']]
    for campo in escritos:
        campo['etiqueta'] = 'N° de cliente'
    for titulo, icono, nombres in _BASE_CLIENTE:
        propios = []
        for clave, etiqueta in nombres.items():
            for campo in de_cliente:
                if campo['clave'] == clave and not campo['usado']:
                    campo['etiqueta'] = etiqueta
                    propios.append(campo)
        filas = [fila(c) for c in (escritos if titulo == 'Cliente' else []) + propios]
        agregar(titulo, icono, filas=filas)

    # Subformularios y búsquedas que quedaron: una sección por cada uno, con su nombre.
    grupos: Dict[str, List[Dict[str, Any]]] = {}
    for campo in campos:
        if not campo['usado'] and campo['padre'] and campo['padre']['clave'] not in padres_cliente:
            grupos.setdefault(campo['padre']['etiqueta'], []).append(campo)
    for titulo, propios in grupos.items():
        con_foto = [c for c in propios if fotos_de(c)]
        agregar(titulo, 'bi-list-check', [bloque([c], []) for c in con_foto],
                [fila(c) for c in propios if not c['usado']])

    # Nada con contenido se pierde: lo que no tiene sección queda al final.
    resto = [c for c in campos if not c['usado']]
    agregar('Otros datos', 'bi-three-dots', [bloque([c], []) for c in resto if fotos_de(c)],
            [fila(c) for c in resto if not c['usado']] + [fila(c) for c in sueltas])
    return secciones


def campos_sin_rellenar(registro) -> List[str]:
    """Preguntas que llegaron sin respuesta. Solo para la información completa del administrador."""
    recibidos = registro.datos_recibidos if isinstance(registro.datos_recibidos, dict) else {}
    _orden, etiquetas = _orden_del_formulario(registro.nombre_formulario or '')
    from integraciones.moreapp_respuestas import etiqueta_campo

    nombres: List[str] = []

    def recorrer(valor):
        for clave, contenido in valor.items():
            if contenido in (None, '', [], {}) or (isinstance(contenido, str) and _vacio(contenido)):
                nombre = etiquetas.get(clave) or ETIQUETAS.get(clave) or etiqueta_campo(clave)
                if nombre not in nombres:
                    nombres.append(nombre)
            elif isinstance(contenido, dict):
                recorrer(contenido)
            elif isinstance(contenido, list):
                for item in contenido:
                    if isinstance(item, dict):
                        recorrer(item)

    data = recibidos.get('data')
    if isinstance(data, dict):
        recorrer(data)
    return nombres
