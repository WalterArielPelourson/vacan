import pandas as pd
import os
import io
import csv

from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, make_response, send_file, current_app
from flask_login import login_required, current_user
from datetime import datetime, date 
# Busca esta línea al principio del archivo y agrégale Caja y MovimientoFinanciero
from app.models import db, Empresa, Sucursal, Usuario, Venta, Cliente, Proveedor, MovimientoCtaCte, Caja, MovimientoFinanciero, Cheque,  CategoriaMovimiento, CierreCaja, Compra, DetalleCompra, MovimientoCtaCteProveedor, Repuesto, HistorialPrecio, get_argentina_time, Traspaso, DetalleTraspaso, DetalleVenta, PagoVenta, Presupuesto, DetallePresupuesto
from werkzeug.security import generate_password_hash
from sqlalchemy import func, or_, and_, extract, text
import requests
from bs4 import BeautifulSoup
from io import BytesIO
from xhtml2pdf import pisa
from flask import make_response
from sqlalchemy.orm import joinedload
from datetime import timedelta
from app.utils.security import roles_required, sucursal_filter, check_owner
from collections import defaultdict






admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

# Decorador para restringir el acceso únicamente a Superadmin
def superadmin_required(f):
    def wrap(*args, **kwargs):
        if current_user.rol != 'superadmin':
            flash("Acceso denegado: Se requieren permisos de Superadmin", "danger")
            return redirect(url_for('inventory.index'))
        return f(*args, **kwargs)
    wrap.__name__ = f.__name__
    return wrap

@admin_bp.route('/dashboard')
@login_required
@superadmin_required
def dashboard():
    empresas = Empresa.query.all()
    sucursales = Sucursal.query.all()
    usuarios = Usuario.query.all()
    return render_template('admin/dashboard.html', empresas=empresas, sucursales=sucursales, usuarios=usuarios)

# --- ABM SUCURSALES ---

@admin_bp.route('/sucursal/nueva', methods=['POST'])
@login_required
@superadmin_required
def nueva_sucursal():
    # Creamos la sucursal con todos los campos (incluyendo los opcionales)
    nueva = Sucursal(
        nombre=request.form.get('nombre'),
        cuit=request.form.get('cuit'),
        direccion=request.form.get('direccion'),
        localidad=request.form.get('localidad'),
        provincia=request.form.get('provincia'),
        celular=request.form.get('celular'),
        celular_alternativo=request.form.get('celular_alternativo'),
        empresa_id=1, # Asignada a Vacan Radiadores (ID 1)
        activo=True
    )
    db.session.add(nueva)
    db.session.commit()
    flash(f"Sucursal {nueva.nombre} creada con éxito", "success")
    return redirect(url_for('admin.dashboard'))

@admin_bp.route('/sucursal/editar/<int:id>', methods=['POST'])
@login_required
@superadmin_required
def editar_sucursal(id):
    suc = Sucursal.query.get_or_404(id)
    # Actualizamos todos los datos desde el formulario
    suc.nombre = request.form.get('nombre')
    suc.cuit = request.form.get('cuit')
    suc.direccion = request.form.get('direccion')
    suc.localidad = request.form.get('localidad')
    suc.provincia = request.form.get('provincia')
    suc.celular = request.form.get('celular')
    suc.celular_alternativo = request.form.get('celular_alternativo')
    
    db.session.commit()
    flash(f"Sucursal {suc.nombre} actualizada correctamente", "success")
    return redirect(url_for('admin.dashboard'))

@admin_bp.route('/sucursal/estado/<int:id>')
@login_required
@superadmin_required
def toggle_sucursal(id):
    suc = Sucursal.query.get_or_404(id)
    suc.activo = not suc.activo  # Alterna entre True y False
    db.session.commit()
    estado = "activada" if suc.activo else "desactivada"
    flash(f"Sucursal {suc.nombre} ha sido {estado}", "info")
    return redirect(url_for('admin.dashboard'))

# --- ABM USUARIOS ---

@admin_bp.route('/usuario/nuevo', methods=['POST'])
@login_required
@superadmin_required
def nuevo_usuario():
    username = request.form.get('username')
    password = request.form.get('password')
    rol = request.form.get('rol')
    sucursal_id = request.form.get('sucursal_id')
    
    # Verificamos si el nombre de usuario ya está tomado
    if Usuario.query.filter_by(username=username).first():
        flash("El nombre de usuario ya existe en el sistema", "danger")
        return redirect(url_for('admin.dashboard'))

    nuevo = Usuario(
        username=username, 
        password_hash=password, # En desarrollo comparamos directo
        rol=rol, 
        sucursal_id=sucursal_id if sucursal_id else None,
        activo=True
    )
    db.session.add(nuevo)
    db.session.commit()
    flash(f"Usuario {username} creado con éxito", "success")
    return redirect(url_for('admin.dashboard'))

@admin_bp.route('/usuario/editar/<int:id>', methods=['POST'])
@login_required
@superadmin_required
def editar_usuario(id):
    user = Usuario.query.get_or_404(id)
    user.rol = request.form.get('rol')
    user.sucursal_id = request.form.get('sucursal_id') or None
    
    # Si se ingresó una nueva contraseña, se actualiza, si no, se mantiene la anterior
    nueva_pass = request.form.get('password')
    if nueva_pass:
        user.password_hash = nueva_pass
        
    db.session.commit()
    flash(f"Datos de {user.username} actualizados correctamente", "success")
    return redirect(url_for('admin.dashboard'))

@admin_bp.route('/usuario/estado/<int:id>')
@login_required
@superadmin_required
def toggle_usuario(id):
    user = Usuario.query.get_or_404(id)
    # Seguridad: Un superadmin no puede desactivarse a sí mismo
    if user.id == current_user.id:
        flash("No puedes desactivar tu propia cuenta de Superadmin", "danger")
    else:
        user.activo = not user.activo
        db.session.commit()
        estado = "activado" if user.activo else "desactivado"
        flash(f"Usuario {user.username} ha sido {estado}", "info")
    return redirect(url_for('admin.dashboard'))

#Selector de caja por id de usuario y sucursal



_caja_activo_verificada = False

def asegurar_columna_activo_caja():
    global _caja_activo_verificada
    if _caja_activo_verificada or not hasattr(Caja, 'activo'):
        return
    try:
        from sqlalchemy import inspect as sa_inspect
        tabla = Caja.__table__.name
        inspector = sa_inspect(db.engine)
        columnas = [col['name'] for col in inspector.get_columns(tabla)]
        if 'activo' not in columnas:
            with db.engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {tabla} ADD COLUMN activo BOOLEAN DEFAULT 1"))
                conn.execute(text(f"UPDATE {tabla} SET activo = 1 WHERE activo IS NULL"))
        _caja_activo_verificada = True
    except Exception as e:
        print(f"Aviso verificando columna activo en Caja: {e}")

@admin_bp.before_app_request
def _verificar_caja_activo_startup():
    asegurar_columna_activo_caja()
 


def asegurar_columna_activo_caja():
    """
    Verifica una vez por arranque si la tabla de Caja en la DB ya tiene la columna 'activo'.
    Si no existe, la agrega automáticamente y marca todas las cajas actuales como activas (1).
    """
    global _caja_activo_verificada
    if _caja_activo_verificada or not hasattr(Caja, 'activo'):
        return
    try:
        from sqlalchemy import inspect as sa_inspect
        tabla = Caja.__table__.name
        inspector = sa_inspect(db.engine)
        columnas = [col['name'] for col in inspector.get_columns(tabla)]
        if 'activo' not in columnas:
            db.session.execute(text(f"ALTER TABLE {tabla} ADD COLUMN activo BOOLEAN DEFAULT 1"))
            db.session.execute(text(f"UPDATE {tabla} SET activo = 1 WHERE activo IS NULL"))
            db.session.commit()
        _caja_activo_verificada = True
    except Exception as e:
        db.session.rollback()
        print(f"Aviso verificando columna activo en Caja: {e}")
               
def obtener_cajas_sucursal(sucursal_id=None, tipo=None, solo_activas=True):
    """
    Devuelve las cajas físicas y cuentas virtuales autorizadas:
    - Si solo_activas=True (por defecto en cobros/pagos/POS/movimientos):
      excluye estrictamente las cajas/cuentas con activo == False.
    - Superadmin: todas (o las de 'sucursal_id' + globales si filtró por sucursal).
    - Admin / Vendedor: las de SU sucursal + las GLOBALES (sucursal_id IS NULL o 0).
      Nunca muestra cajas ni cuentas virtuales de otras sucursales.
    """
    query = Caja.query

    if solo_activas and hasattr(Caja, 'activo'):
        query = query.filter(or_(Caja.activo == True, Caja.activo.is_(None)))

    if tipo:
        query = query.filter(Caja.tipo == tipo)

    rol_usuario = (getattr(current_user, 'rol', '') or '').strip().lower()

    if rol_usuario == 'superadmin':
        if sucursal_id:
            query = query.filter(
                or_(Caja.sucursal_id == sucursal_id, Caja.sucursal_id.is_(None), Caja.sucursal_id == 0)
            )
    else:
        if current_user.sucursal_id:
            query = query.filter(
                or_(Caja.sucursal_id == current_user.sucursal_id, Caja.sucursal_id.is_(None), Caja.sucursal_id == 0)
            )
        else:
            query = query.filter(or_(Caja.sucursal_id.is_(None), Caja.sucursal_id == 0))

    cajas = query.all()

    # Doble resguardo en Python para garantizar que jamás se filtre una inactiva
    if solo_activas:
        cajas = [c for c in cajas if getattr(c, 'activo', True) is not False]

    # Ordenamos: primero las de la sucursal, luego las globales, y alfabéticamente
    cajas.sort(key=lambda c: (0 if (c.sucursal_id and c.sucursal_id != 0) else 1, c.tipo or '', (c.nombre or '').lower()))
    return cajas


def obtener_caja_autorizada(caja_id, solo_activas=True):
    """
    Valida en backend que la caja/cuenta seleccionada exista, esté activa (si solo_activas=True)
    y sea propia de la sucursal del usuario o Global (sucursal_id is None / 0).
    """
    if not caja_id:
        return None
    try:
        cid = int(caja_id)
    except (TypeError, ValueError):
        return None

    caja = Caja.query.get(cid)
    if not caja:
        return None

    if solo_activas and getattr(caja, 'activo', True) is False:
        return None

    rol_usuario = (getattr(current_user, 'rol', '') or '').strip().lower()
    if rol_usuario == 'superadmin':
        return caja

    if caja.sucursal_id is None or caja.sucursal_id == 0 or caja.sucursal_id == current_user.sucursal_id:
        return caja

    return None

# --- SECCIÓN DE REPORTES ---

@admin_bp.route('/reportes')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def reportes():
    # 1. CAPTURA DE PARÁMETROS DESDE LA URL
    hoy_arg = get_argentina_time().date()
    sucursal_id = request.args.get('sucursal_id', type=int)
    desde = request.args.get('desde', hoy_arg.replace(day=1).strftime('%Y-%m-%d'))
    hasta = request.args.get('hasta', hoy_arg.strftime('%Y-%m-%d'))
    metodo_pago = request.args.get('metodo_pago')
    proveedor_id = request.args.get('proveedor_id', type=int)
    cliente_id = request.args.get('cliente_id', type=int) # <--- NUEVO: Filtro por Cliente

    try:
        desde_dt = datetime.strptime(desde, '%Y-%m-%d')
    except Exception:
        desde_dt = datetime.combine(hoy_arg.replace(day=1), datetime.min.time())
        desde = desde_dt.strftime('%Y-%m-%d')

    try:
        hasta_dt = datetime.strptime(hasta + " 23:59:59", '%Y-%m-%d %H:%M:%S')
    except Exception:
        hasta_dt = datetime.combine(hoy_arg, datetime.max.time())
        hasta = hoy_arg.strftime('%Y-%m-%d')

    if hasta_dt < desde_dt:
        hasta_dt = datetime.combine(desde_dt.date(), datetime.max.time())
        hasta = desde_dt.strftime('%Y-%m-%d')

    # 2. CONSULTA BASE CON OPTIMIZACIÓN (Eager Loading)
    query_ventas = Venta.query.options(
        joinedload(Venta.detalles).joinedload(DetalleVenta.repuesto),
        joinedload(Venta.pagos),
        joinedload(Venta.cliente),
        joinedload(Venta.sucursal),
        # Traemos los movimientos de tesorería y cta cte
        joinedload(Venta.movimientos_cta),
        joinedload(Venta.movimientos_fina) # Asegúrate de que esta relación exista en tu Models.py
    )

    # 3. FILTROS DINÁMICOS
    if sucursal_id:
        query_ventas = query_ventas.filter(Venta.sucursal_id == sucursal_id)
    
    if cliente_id: # <--- NUEVO: Filtro por Cliente
        query_ventas = query_ventas.filter(Venta.cliente_id == cliente_id)

    query_ventas = query_ventas.filter(Venta.fecha >= desde_dt)
    query_ventas = query_ventas.filter(Venta.fecha <= hasta_dt)

    # FILTRO DE PAGO (Lógica corregida de PagoVenta)
    if metodo_pago:
        if metodo_pago == 'CTA_CTE':
            # Ventas con saldo pendiente
            query_ventas = query_ventas.filter(Venta.total > Venta.total_pagado)
        else:
            # Ventas con al menos un pago de este tipo
            query_ventas = query_ventas.join(PagoVenta).filter(PagoVenta.metodo == metodo_pago)

    # Filtro por Proveedor de los productos vendidos
    if proveedor_id:
        query_ventas = query_ventas.join(DetalleVenta).join(Repuesto).filter(Repuesto.proveedor_id == proveedor_id)

    # 4. EJECUCIÓN Y CÁLCULOS
    #ventas = query_ventas.order_by(Venta.id.desc()).all()
    #total_recaudado = sum(v.total for v in ventas)
    ventas = query_ventas.order_by(Venta.id.desc()).all()
    
    total_bruto = sum(v.total for v in ventas)
    ventas_ids = [v.id for v in ventas]

    # Calcular devoluciones de estas ventas
    devs_caja = db.session.query(func.sum(MovimientoFinanciero.monto)).filter(
        MovimientoFinanciero.venta_id.in_(ventas_ids) if ventas_ids else False,
        MovimientoFinanciero.metodo_detalle == 'DEVOLUCION'
    ).scalar() or 0.0

    devs_cta = db.session.query(func.sum(func.abs(MovimientoCtaCte.monto))).filter(
        MovimientoCtaCte.venta_id.in_(ventas_ids) if ventas_ids else False,
        MovimientoCtaCte.tipo == 'DEVOLUCION'
    ).scalar() or 0.0

    total_devoluciones = devs_caja + devs_cta
    total_neto = total_bruto - total_devoluciones
    
    
    # 5. DATOS PARA LOS SELECTORES DEL FORMULARIO
    sucursales = Sucursal.query.filter_by(activo=True).all()
    proveedores = Proveedor.query.filter_by(activo=True).all()
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all() # <--- NUEVO

    # AGREGAR ESTA LÍNEA antes del return:
    cajas = Caja.query.filter(or_(Caja.sucursal_id == current_user.sucursal_id, Caja.tipo == 'VIRTUAL')).all()
    
    return render_template('admin/reportes.html', 
                           ventas=ventas, 
                           #total=total_recaudado,
                           total=total_neto,
                           total_bruto=total_bruto,
                           total_devoluciones=total_devoluciones, 
                           cantidad=len(ventas),
                           sucursales=sucursales, 
                           proveedores=proveedores, 
                           clientes=clientes, # <--- Enviamos lista de clientes
                           cajas=cajas,
                           sucursal_actual=Sucursal.query.get(sucursal_id) if sucursal_id else None,
                           filtros={
                               'desde': desde, 
                               'hasta': hasta, 
                               'metodo': metodo_pago, 
                               'prov_id': proveedor_id,
                               'cliente_id': cliente_id # <--- Guardamos estado del filtro
                           })    
    
from app.models import Cliente, Proveedor

@admin_bp.route('/contactos')
@login_required
def lista_contactos():
    clientes = Cliente.query.all()
    proveedores = Proveedor.query.all()
    # Lista de condiciones de IVA típicas en Argentina para los selectores
    condiciones_iva = [
        "Responsable Inscripto", 
        "Monotributista", 
        "Exento", 
        "Consumidor Final", 
        "No Responsable"
    ]
    return render_template('admin/contactos.html', clientes=clientes, proveedores=proveedores, condiciones=condiciones_iva)



#CLIENTE PROVEEDOR
@admin_bp.route('/cliente/nuevo', methods=['POST'])
@login_required
def nuevo_cliente():
    # --- PUNTO 2: DETECTAR EL ORIGEN DEL PEDIDO ---
    # Esto permite que si venimos del POS, el sistema nos regrese allí
    cuit = request.form.get('cuit').strip()
    next_page = request.args.get('next') 
    # Verificar si el CUIT ya existe
    if cuit and cuit != "00-00000000-0": # No verificamos si es consumidor final genérico
        existente = Cliente.query.filter_by(cuit=cuit).first()
        if existente:
            flash(f"El CUIT/DNI {cuit} ya está registrado a nombre de {existente.razon_social}.", "warning")
            return redirect(url_for('inventory.pos' if next_page == 'pos' else 'admin.lista_contactos'))
    

    nuevo = Cliente(
        razon_social=request.form.get('razon_social').upper(),
        cuit=request.form.get('cuit'),
        condicion_iva=request.form.get('condicion_iva'),
        direccion=request.form.get('direccion'),
        localidad=request.form.get('localidad'),
        provincia=request.form.get('provincia'),
        telefono=request.form.get('telefono'),
        email=request.form.get('email'),
        iibb=request.form.get('iibb'),
        activo=True # Aseguramos que el nuevo cliente inicie como activo
    )
    
    db.session.add(nuevo)
    db.session.commit()
    
    flash(f"Cliente {nuevo.razon_social} registrado con éxito", "success")

    # --- LÓGICA DE RETORNO INTELIGENTE ---
    if next_page == 'pos':
        return redirect(url_for('inventory.pos'))
    
    return redirect(url_for('admin.lista_contactos'))




@admin_bp.route('/proveedor/nuevo', methods=['POST'])
@login_required
def nuevo_proveedor():
    cuit = request.form.get('cuit').strip()
    
    # --- VERIFICACIÓN DE DUPLICADOS ---
    # Buscamos si ya existe un proveedor con ese CUIT
    existente = Proveedor.query.filter_by(cuit=cuit).first()
    
    if existente:
        flash(f"Error: El CUIT {cuit} ya pertenece al proveedor '{existente.razon_social}'.", "danger")
        return redirect(url_for('admin.lista_contactos'))
    # ----------------------------------

    try:
        nuevo = Proveedor(
            razon_social=request.form.get('razon_social').upper(),
            cuit=cuit,
            condicion_iva=request.form.get('condicion_iva'),
            direccion=request.form.get('direccion'),
            telefono=request.form.get('telefono'),
            iibb=request.form.get('iibb'),
            activo=True
        )
        db.session.add(nuevo)
        db.session.commit()
        flash(f"Proveedor {nuevo.razon_social} registrado con éxito", "success")
    except Exception as e:
        db.session.rollback() # Limpia la sesión si algo falla
        flash(f"Error al guardar: {str(e)}", "danger")
        
    return redirect(url_for('admin.lista_contactos'))


# --- EDICIÓN E INACTIVACIÓN DE CLIENTES ---

@admin_bp.route('/cliente/editar/<int:id>', methods=['POST'])
@login_required
def editar_cliente(id):
    c = Cliente.query.get_or_404(id)
    c.razon_social = request.form.get('razon_social').upper()
    c.cuit = request.form.get('cuit')
    c.condicion_iva = request.form.get('condicion_iva')
    c.direccion = request.form.get('direccion')
    c.localidad = request.form.get('localidad')
    c.provincia = request.form.get('provincia')
    c.telefono = request.form.get('telefono')
    c.email = request.form.get('email')
    c.iibb = request.form.get('iibb')
    db.session.commit()
    flash(f"Cliente {c.razon_social} actualizado.", "success")
    return redirect(url_for('admin.lista_contactos'))

@admin_bp.route('/cliente/estado/<int:id>')
@login_required
def toggle_cliente(id):
    c = Cliente.query.get_or_404(id)
    c.activo = not c.activo
    db.session.commit()
    estado = "activado" if c.activo else "inactivado"
    flash(f"Cliente {c.razon_social} {estado}.", "info")
    return redirect(url_for('admin.lista_contactos'))

# --- EDICIÓN E INACTIVACIÓN DE PROVEEDORES ---

@admin_bp.route('/proveedor/editar/<int:id>', methods=['POST'])
@login_required
def editar_proveedor(id):
    p = Proveedor.query.get_or_404(id)
    p.razon_social = request.form.get('razon_social').upper()
    p.cuit = request.form.get('cuit')
    p.condicion_iva = request.form.get('condicion_iva')
    p.direccion = request.form.get('direccion')
    p.telefono = request.form.get('telefono')
    p.iibb = request.form.get('iibb')
    db.session.commit()
    flash(f"Proveedor {p.razon_social} actualizado.", "success")
    return redirect(url_for('admin.lista_contactos'))

@admin_bp.route('/proveedor/estado/<int:id>')
@login_required
def toggle_proveedor(id):
    p = Proveedor.query.get_or_404(id)
    p.activo = not p.activo
    db.session.commit()
    estado = "activado" if p.activo else "inactivado"
    flash(f"Proveedor {p.razon_social} {estado}.", "info")
    return redirect(url_for('admin.lista_contactos'))


@admin_bp.route('/cta-cte-proveedores')
@login_required
@roles_required('admin', 'superadmin')
def lista_cta_cte_proveedores():
    # 1. Parámetros de Filtro y Ordenamiento
    filtro_saldo = request.args.get('filtro_saldo', 'todos').strip()  # todos | con_saldo | a_pagar | sin_saldo | a_favor
    orden = request.args.get('orden', 'razon_asc').strip()            # razon_asc | razon_desc | saldo_desc | saldo_asc | cuit_asc
    q = request.args.get('q', '').strip().lower()
    f_sucursal = request.args.get('sucursal_id', type=int)

    if current_user.rol == 'admin':
        f_sucursal = current_user.sucursal_id

    # 2. Catálogo de Proveedores
    proveedores = Proveedor.query.order_by(Proveedor.razon_social).all()

    # 3. Cálculo optimizado de saldos en una sola consulta SQL
    # (Reemplaza MovimientoProveedor por el nombre exacto de tu modelo si difiere)
    saldos_query = db.session.query(
        MovimientoProveedor.proveedor_id,
        func.sum(MovimientoProveedor.monto)
    )
    if f_sucursal and hasattr(MovimientoProveedor, 'sucursal_id'):
        saldos_query = saldos_query.filter(MovimientoProveedor.sucursal_id == f_sucursal)

    saldos_map = {
        pid: round(float(monto or 0.0), 2)
        for pid, monto in saldos_query.group_by(MovimientoProveedor.proveedor_id).all()
    }

    saldos = []
    total_a_pagar = 0.0
    total_a_favor = 0.0
    cant_a_pagar = 0
    cant_al_dia = 0
    cant_a_favor = 0

    for p in proveedores:
        saldo_individual = saldos_map.get(p.id, 0.0)
        if abs(saldo_individual) < 0.01:
            saldo_individual = 0.0

        tiene_saldo = (saldo_individual != 0.0)

        if saldo_individual > 0:
            estado_saldo = 'A PAGAR'
        elif saldo_individual < 0:
            estado_saldo = 'A FAVOR'
        else:
            estado_saldo = 'AL DIA'

        razon = (getattr(p, 'razon_social', None) or getattr(p, 'nombre', '') or '').strip()
        cuit = (getattr(p, 'cuit', '') or '').strip()

        if q and (q not in razon.lower() and q not in cuit.lower()):
            continue

        if filtro_saldo == 'con_saldo' and not tiene_saldo:
            continue
        elif filtro_saldo == 'a_pagar' and saldo_individual <= 0:
            continue
        elif filtro_saldo == 'sin_saldo' and tiene_saldo:
            continue
        elif filtro_saldo == 'a_favor' and saldo_individual >= 0:
            continue

        saldos.append({
            'id': p.id,
            'razon_social': razon,
            'cuit': cuit,
            'saldo': saldo_individual,
            'tiene_saldo': tiene_saldo,
            'estado': estado_saldo
        })

        if saldo_individual > 0:
            total_a_pagar += saldo_individual
            cant_a_pagar += 1
        elif saldo_individual < 0:
            total_a_favor += abs(saldo_individual)
            cant_a_favor += 1
        else:
            cant_al_dia += 1

    # 4. Ordenamiento
    if orden == 'saldo_desc':
        saldos.sort(key=lambda x: x['saldo'], reverse=True)
    elif orden == 'saldo_asc':
        saldos.sort(key=lambda x: x['saldo'], reverse=False)
    elif orden == 'razon_desc':
        saldos.sort(key=lambda x: x['razon_social'].lower(), reverse=True)
    elif orden == 'cuit_asc':
        saldos.sort(key=lambda x: x['cuit'].lower(), reverse=False)
    else:
        saldos.sort(key=lambda x: x['razon_social'].lower(), reverse=False)

    sucursales = Sucursal.query.order_by(Sucursal.nombre).all() if current_user.rol == 'superadmin' else []

    return render_template(
        'admin/cta_cte_proveedores.html',
        saldos=saldos,
        total_global=round(total_a_pagar, 2),
        total_a_favor=round(total_a_favor, 2),
        cant_a_pagar=cant_a_pagar,
        cant_al_dia=cant_al_dia,
        cant_a_favor=cant_a_favor,
        filtro_saldo=filtro_saldo,
        orden=orden,
        q=request.args.get('q', ''),
        sucursal_id=f_sucursal,
        sucursales=sucursales
    )
    
@admin_bp.route('/proveedores/saldos')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def lista_saldos_proveedores():
    # 1. Parámetros de Filtro y Ordenamiento
    filtro_saldo = request.args.get('filtro_saldo', 'todos').strip()  # todos | con_saldo | a_pagar | sin_saldo | a_favor
    orden = request.args.get('orden', 'razon_asc').strip()            # razon_asc | razon_desc | saldo_desc | saldo_asc | cuit_asc
    q = request.args.get('q', '').strip().lower()
    f_sucursal = request.args.get('sucursal_id', type=int)

    if current_user.rol == 'admin':
        f_sucursal = current_user.sucursal_id

    # 2. Obtener todos los proveedores ordenados inicialmente por razón social
    proveedores = Proveedor.query.order_by(Proveedor.razon_social).all()

    # --- APLICACIÓN DEL PUNTO 3-A: FILTRO DE SUCURSAL EN SALDOS (1 sola consulta) ---
    query_saldos = db.session.query(
        MovimientoCtaCteProveedor.proveedor_id,
        func.sum(MovimientoCtaCteProveedor.monto)
    )
    if current_user.rol == 'admin':
        # El Administrador solo suma facturas y pagos realizados en SU sucursal
        query_saldos = query_saldos.filter(MovimientoCtaCteProveedor.sucursal_id == current_user.sucursal_id)
    elif f_sucursal:
        # El Superadmin puede filtrar opcionalmente por una sucursal específica
        query_saldos = query_saldos.filter(MovimientoCtaCteProveedor.sucursal_id == f_sucursal)

    saldos_map = {
        pid: round(float(monto or 0.0), 2)
        for pid, monto in query_saldos.group_by(MovimientoCtaCteProveedor.proveedor_id).all()
    }
    # ------------------------------------------------------------------------------

    resumen = []
    deuda_total_general = 0.0
    total_a_favor = 0.0
    cant_a_pagar = 0
    cant_al_dia = 0
    cant_a_favor = 0

    for p in proveedores:
        saldo_individual = saldos_map.get(p.id, 0.0)
        if abs(saldo_individual) < 0.01:
            saldo_individual = 0.0

        tiene_saldo = (saldo_individual != 0.0)

        if saldo_individual > 0:
            estado_saldo = 'A PAGAR'
        elif saldo_individual < 0:
            estado_saldo = 'A FAVOR'
        else:
            estado_saldo = 'AL DIA'

        razon = (p.razon_social or '').strip()
        cuit = (p.cuit or '').strip()

        # Filtro de búsqueda por Razón Social o CUIT
        if q and (q not in razon.lower() and q not in cuit.lower()):
            continue

        # Filtro por Estado de Saldo
        if filtro_saldo == 'con_saldo' and not tiene_saldo:
            continue
        elif filtro_saldo == 'a_pagar' and saldo_individual <= 0:
            continue
        elif filtro_saldo == 'sin_saldo' and tiene_saldo:
            continue
        elif filtro_saldo == 'a_favor' and saldo_individual >= 0:
            continue

        resumen.append({
            'id': p.id,
            'razon_social': razon,
            'cuit': cuit,
            'saldo': saldo_individual,
            'tiene_saldo': tiene_saldo,
            'estado': estado_saldo
        })

        # Sumamos al total general (solo si el saldo es deudor) y contadores
        if saldo_individual > 0:
            deuda_total_general += saldo_individual
            cant_a_pagar += 1
        elif saldo_individual < 0:
            total_a_favor += abs(saldo_individual)
            cant_a_favor += 1
        else:
            cant_al_dia += 1

    # 3. Ordenamiento
    if orden == 'saldo_desc':
        resumen.sort(key=lambda x: x['saldo'], reverse=True)
    elif orden == 'saldo_asc':
        resumen.sort(key=lambda x: x['saldo'], reverse=False)
    elif orden == 'razon_desc':
        resumen.sort(key=lambda x: x['razon_social'].lower(), reverse=True)
    elif orden == 'cuit_asc':
        resumen.sort(key=lambda x: x['cuit'].lower(), reverse=False)
    else:
        # Por defecto: razon_asc (A - Z)
        resumen.sort(key=lambda x: x['razon_social'].lower(), reverse=False)

    # 4. Variables para el Modal de Pago (FILTRADAS POR SEGURIDAD)
    # Usamos sucursal_filter para que el Admin solo vea sus propias cajas (Mostrador, Grande, etc.)
    todas_las_cajas = sucursal_filter(Caja.query, Caja).all()

    # Los cheques en cartera se muestran todos (usualmente la cartera es compartida o central)
    cheques_en_cartera = Cheque.query.filter_by(estado='EN_CARTERA').all()

    sucursales = Sucursal.query.order_by(Sucursal.nombre).all() if current_user.rol == 'superadmin' else []

    return render_template(
        'admin/proveedores_saldos.html',
        proveedores=resumen,
        total_general=round(deuda_total_general, 2),
        cajas=todas_las_cajas,
        cheques_en_cartera=cheques_en_cartera,
        total_a_favor=round(total_a_favor, 2),
        cant_a_pagar=cant_a_pagar,
        cant_al_dia=cant_al_dia,
        cant_a_favor=cant_a_favor,
        filtro_saldo=filtro_saldo,
        orden=orden,
        q=request.args.get('q', ''),
        sucursal_id=f_sucursal,
        sucursales=sucursales
    )      
    
@admin_bp.route('/proveedores/pago/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def registrar_pago_proveedor(id):
    prov = Proveedor.query.get_or_404(id)
    
    # Capturamos los datos del modal
    monto = float(request.form.get('monto'))
    caja_id = request.form.get('caja_id') # <--- ID de la caja seleccionada (Mostrador, Grande o Virtual)
    medio = request.form.get('medio_pago')
    referencia = request.form.get('referencia') or "S/R"

    # 1. Registro en la Cta Cte del Proveedor (Baja la deuda histórica)
    nuevo_pago_prov = MovimientoCtaCteProveedor(
        proveedor_id=id,
        monto=-monto, 
        descripcion=f"Pago con {medio} - Ref: {referencia}"
    )
    db.session.add(nuevo_pago_prov)

    # 2. PROCESAMIENTO SEGÚN EL MEDIO DE PAGO
    if medio == 'CHEQUE_TERCEROS':
        # --- CASO A: ENDOSO DE CHEQUE ---
        cheque_id = request.form.get('cheque_id')
        ch = Cheque.query.get(cheque_id)
        
        if ch:
            ch.estado = 'ENTREGADO'
            ch.proveedor_id = id 
            
            # Buscamos la caja de donde sale el "papel" (Elegida en el modal)
            caja_donde_estaba = Caja.query.get(caja_id)
            if caja_donde_estaba:
                caja_donde_estaba.saldo_actual -= ch.monto
                mov_f_ch = MovimientoFinanciero(
                    caja_id=caja_donde_estaba.id,
                    monto=ch.monto,
                    tipo='EGRESO',
                    motivo=f"Endoso Cheque {ch.banco} N°{ch.numero} a {prov.razon_social}",
                    metodo_detalle='CHEQUE_TERCEROS',
                    usuario_id=current_user.id
                )
                db.session.add(mov_f_ch)
        else:
            flash("Error: El cheque seleccionado no es válido.", "danger")
            return redirect(url_for('admin.detalle_cta_cte_proveedor', id=id))

    else:
        # --- CASO B: EFECTIVO (MOSTRADOR O GRANDE) O TRANSFERENCIA ---
        # El sistema usa el caja_id que vos elegiste (Caja Grande, Banco, etc.)
        caja_elegida = Caja.query.get(caja_id)
        
        if caja_elegida:
            # Descuento real del saldo de ESA caja específica
            caja_elegida.saldo_actual -= monto
            
            # Registro en el historial de ESA caja
            mov_f = MovimientoFinanciero(
                caja_id=caja_elegida.id,
                monto=monto,
                tipo='EGRESO',
                motivo=f"Pago a Proveedor: {prov.razon_social}",
                metodo_detalle=medio,
                usuario_id=current_user.id
            )
            db.session.add(mov_f)
        else:
            flash("Error: Debe seleccionar una cuenta de origen válida.", "danger")
            return redirect(url_for('admin.detalle_cta_cte_proveedor', id=id))

    db.session.commit()
    flash(f"Operación exitosa. Se actualizaron los saldos de {caja_elegida.nombre if medio != 'CHEQUE_TERCEROS' else 'Caja'}.", "success")
    return redirect(url_for('admin.detalle_cta_cte_proveedor', id=id))

   

from app.utils.security import sucursal_filter # Asegúrate de que esté importado

@admin_bp.route('/proveedores/detalle/<int:id>')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def detalle_cta_cte_proveedor(id):
    proveedor = Proveedor.query.get_or_404(id)
    
    # --- CAPTURA DEL FILTRO DE SUCURSAL ---
    f_sucursal = request.args.get('sucursal_id', type=int)
    
    # --- FILTRO DE MOVIMIENTOS POR SUCURSAL CON DETALLES DE COMPRA (Eager Loading) ---
    # Iniciamos la consulta filtrando por el proveedor elegido y cargando la compra con sus renglones y repuestos
    query_m = MovimientoCtaCteProveedor.query.options(
        joinedload(MovimientoCtaCteProveedor.compra)
            .joinedload(Compra.detalles)
            .joinedload(DetalleCompra.repuesto)
    ).filter_by(proveedor_id=id)
    
    if current_user.rol in ['admin', 'vendedor']:
        # El Administrador y el Vendedor solo ven las facturas y pagos de SU sucursal
        query_m = query_m.filter_by(sucursal_id=current_user.sucursal_id)
        f_sucursal = current_user.sucursal_id # Forzamos el ID para la lógica posterior
    elif f_sucursal:
        # El Superadmin puede filtrar por la sucursal seleccionada
        query_m = query_m.filter_by(sucursal_id=f_sucursal)
    
    # Obtenemos los movimientos ordenados por fecha
    movimientos = query_m.order_by(MovimientoCtaCteProveedor.fecha.desc()).all()
    
    # 2. CALCULAR SALDO REAL SEGÚN EL FILTRO
    # Sumamos los montos de la lista filtrada para que el saldo coincida con lo que se ve
    saldo_actual = sum(m.monto for m in movimientos)
    
    # 3. VARIABLES PARA EL MODAL DE PAGO Y SELECTORES
    # Traemos todas las sucursales para el dropdown del filtro (Superadmin)
    sucursales = Sucursal.query.filter_by(activo=True).all()

    # Filtramos las cajas/cuentas:
    # Si hay una sucursal filtrada, mostramos solo sus cajas para que el pago sea coherente
    if f_sucursal:
        cajas = Caja.query.filter_by(sucursal_id=f_sucursal).all()
    else:
        # Si no hay filtro, usamos el sucursal_filter estándar (que filtra si es Admin)
        cajas = sucursal_filter(Caja.query, Caja).all()
    
     # Solo cajas físicas y cuentas virtuales ACTIVAS (Sucursal + Globales)
    cajas = obtener_cajas_sucursal(sucursal_id=f_sucursal, solo_activas=True)
    
    # Los cheques en cartera se mantienen globales (en mano)
    cheques_en_cartera = Cheque.query.filter_by(estado='EN_CARTERA').all()
    
    return render_template('admin/proveedores_detalle.html', 
                           proveedor=proveedor, 
                           movimientos=movimientos, 
                           saldo=saldo_actual,
                           cajas=cajas,
                           sucursales=sucursales,
                           f_sucursal=f_sucursal,
                           cheques_en_cartera=cheques_en_cartera) 
    
#@admin_bp.route('/cta-cte')
#@login_required
#@roles_required('admin', 'superadmin', 'vendedor')
#def lista_cta_cte():
#    saldos = []
#    total_global_sucursal = 0

    # 1. Filtro de Clientes: Solo traer clientes que operaron en MI sucursal
    #if current_user.rol == 'admin':
    #if current_user.rol in ['admin', 'vendedor']:
    #    clientes = Cliente.query.join(MovimientoCtaCte).filter(
    #        MovimientoCtaCte.sucursal_id == current_user.sucursal_id
    #    ).distinct().all()
    #else:
    #    clientes = Cliente.query.all()

    #for c in clientes:
    #    # 2. Filtro de Saldo: Sumar solo lo que pertenece a esta sucursal
    #    query_m = MovimientoCtaCte.query.filter_by(cliente_id=c.id)
    #    if current_user.rol == 'admin':
    #        query_m = query_m.filter_by(sucursal_id=current_user.sucursal_id)
    #    
    #    saldo_individual = db.session.query(func.sum(MovimientoCtaCte.monto)).filter(
    #        MovimientoCtaCte.id.in_([m.id for m in query_m.all()])
    #    ).scalar() or 0
    #    
    #    # 3. Solo mostrar si hay deuda en esta sucursal
    #    #if saldo_individual != 0:
    #    saldos.append({
    #        'id': c.id,
    #        'razon_social': c.razon_social,
    #        'cuit': c.cuit,
    #        'saldo': saldo_individual
    #        })
    #    if saldo_individual >= 0:
    #        total_global_sucursal += saldo_individual

    #return render_template('admin/cta_cte_lista.html', 
    #                       saldos=saldos, 
    #                       total_global=total_global_sucursal)
    # 1. Filtro de Clientes: Solo traer clientes que operaron en MI sucursal (Admin y Vendedor)
#    if current_user.rol in ['admin', 'vendedor']:
#        clientes = Cliente.query.join(MovimientoCtaCte).filter(
#            MovimientoCtaCte.sucursal_id == current_user.sucursal_id
#        ).distinct().all()
#    else:
#        clientes = Cliente.query.all()

#    for c in clientes:
#        # 2. Filtro de Saldo: Sumar solo lo que pertenece a esta sucursal (Admin y Vendedor)
#        query_m = MovimientoCtaCte.query.filter_by(cliente_id=c.id)
#        if current_user.rol in ['admin', 'vendedor']:
#            query_m = query_m.filter_by(sucursal_id=current_user.sucursal_id)
        
#        saldo_individual = db.session.query(func.sum(MovimientoCtaCte.monto)).filter(
#            MovimientoCtaCte.id.in_([m.id for m in query_m.all()])
#        ).scalar() or 0
#        
        # 3. Solo mostrar si hay deuda en esta sucursal
        #if saldo_individual != 0:
#        saldos.append({
#            'id': c.id,
#            'razon_social': c.razon_social,
#            'cuit': c.cuit,
#            'saldo': saldo_individual
#        })
#        if saldo_individual >= 0:
#            total_global_sucursal += saldo_individual

#    return render_template('admin/cta_cte_lista.html', 
#                           saldos=saldos, 
#                           total_global=total_global_sucursal)


@admin_bp.route('/cta-cte')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def lista_cta_cte():
    # 1. Parámetros de Filtro y Ordenamiento
    filtro_saldo = request.args.get('filtro_saldo', 'todos').strip()  # todos | con_saldo | deudores | sin_saldo | a_favor
    orden = request.args.get('orden', 'razon_asc').strip()            # razon_asc | razon_desc | saldo_desc | saldo_asc | cuit_asc
    q = request.args.get('q', '').strip().lower()
    f_sucursal = request.args.get('sucursal_id', type=int)

    if current_user.rol in ['admin', 'vendedor']:
        f_sucursal = current_user.sucursal_id

    # 2. Filtro de Clientes
    if current_user.rol in ['admin', 'vendedor'] or f_sucursal:
        clientes = Cliente.query.join(MovimientoCtaCte).filter(
            MovimientoCtaCte.sucursal_id == f_sucursal
        ).distinct().order_by(Cliente.razon_social).all()
    else:
        clientes = Cliente.query.order_by(Cliente.razon_social).all()

    # 3. Cálculo optimizado de saldos en una sola consulta SQL
    saldos_query = db.session.query(
        MovimientoCtaCte.cliente_id,
        func.sum(MovimientoCtaCte.monto)
    )
    if f_sucursal:
        saldos_query = saldos_query.filter(MovimientoCtaCte.sucursal_id == f_sucursal)

    saldos_map = {
        cid: round(float(monto or 0.0), 2)
        for cid, monto in saldos_query.group_by(MovimientoCtaCte.cliente_id).all()
    }

    saldos = []
    total_global_sucursal = 0.0
    total_a_favor = 0.0
    cant_deudores = 0
    cant_al_dia = 0
    cant_a_favor = 0

    for c in clientes:
        saldo_individual = saldos_map.get(c.id, 0.0)
        # Normalizar posibles -0.00 por decimales flotantes
        if abs(saldo_individual) < 0.01:
            saldo_individual = 0.0

        tiene_saldo = (saldo_individual != 0.0)

        if saldo_individual > 0:
            estado_saldo = 'DEUDOR'
        elif saldo_individual < 0:
            estado_saldo = 'A FAVOR'
        else:
            estado_saldo = 'AL DIA'

        # Filtro de búsqueda por Razón Social o CUIT
        razon = (c.razon_social or '').strip()
        cuit = (c.cuit or '').strip()
        if q and (q not in razon.lower() and q not in cuit.lower()):
            continue

        # Filtro por Estado de Saldo
        if filtro_saldo == 'con_saldo' and not tiene_saldo:
            # Clientes con saldo distinto de $0 (Deudores o A Favor)
            continue
        elif filtro_saldo == 'deudores' and saldo_individual <= 0:
            # Solo clientes que deben (> $0)
            continue
        elif filtro_saldo == 'sin_saldo' and tiene_saldo:
            # Solo clientes al día ($0.00)
            continue
        elif filtro_saldo == 'a_favor' and saldo_individual >= 0:
            # Solo clientes con saldo a favor (< $0)
            continue

        saldos.append({
            'id': c.id,
            'razon_social': razon,
            'cuit': cuit,
            'saldo': saldo_individual,
            'tiene_saldo': tiene_saldo,
            'estado': estado_saldo
        })

        # Contadores y totales sobre el resultado filtrado
        if saldo_individual > 0:
            total_global_sucursal += saldo_individual
            cant_deudores += 1
        elif saldo_individual < 0:
            total_a_favor += abs(saldo_individual)
            cant_a_favor += 1
        else:
            cant_al_dia += 1

    # 4. Ordenamiento
    if orden == 'saldo_desc':
        saldos.sort(key=lambda x: x['saldo'], reverse=True)
    elif orden == 'saldo_asc':
        saldos.sort(key=lambda x: x['saldo'], reverse=False)
    elif orden == 'razon_desc':
        saldos.sort(key=lambda x: x['razon_social'].lower(), reverse=True)
    elif orden == 'cuit_asc':
        saldos.sort(key=lambda x: x['cuit'].lower(), reverse=False)
    else:
        # Por defecto: razon_asc (A - Z)
        saldos.sort(key=lambda x: x['razon_social'].lower(), reverse=False)

    sucursales = Sucursal.query.order_by(Sucursal.nombre).all() if current_user.rol == 'superadmin' else []

    return render_template(
        'admin/cta_cte_lista.html',
        saldos=saldos,
        total_global=round(total_global_sucursal, 2),
        total_a_favor=round(total_a_favor, 2),
        cant_deudores=cant_deudores,
        cant_al_dia=cant_al_dia,
        cant_a_favor=cant_a_favor,
        filtro_saldo=filtro_saldo,
        orden=orden,
        q=request.args.get('q', ''),
        sucursal_id=f_sucursal,
        sucursales=sucursales
    )
#@admin_bp.route('/cta-cte/<int:cliente_id>')
#@login_required
#def detalle_cta_cte(cliente_id):
#    cliente = Cliente.query.get_or_404(cliente_id)
#    movimientos = MovimientoCtaCte.query.filter_by(cliente_id=cliente_id).order_by(MovimientoCtaCte.fecha.desc()).all()
#    saldo_actual = sum(m.monto for m in movimientos)
#    cajas = Caja.query.all() 
#    
#    # --- NUEVO: Enviamos la fecha de hoy ---
#    hoy = get_argentina_time().date() 
#    
#    return render_template('admin/cta_cte_detalle.html', 
#                           cliente=cliente, 
#                           movimientos=movimientos, 
#                           saldo=saldo_actual,
#                           cajas=cajas,
#                           hoy=hoy) # <--- Variable clave
    


#@admin_bp.route('/cta-cte/<int:cliente_id>')
#@login_required
#@roles_required('admin', 'superadmin')
#def detalle_cta_cte(cliente_id):
#    cliente = Cliente.query.get_or_404(cliente_id)
#    
#    # --- CAMBIO AQUÍ: Forzamos la carga de la venta y sus detalles ---
#    movimientos = MovimientoCtaCte.query.options(
#        joinedload(MovimientoCtaCte.venta).joinedload(Venta.detalles)
#    ).filter_by(cliente_id=cliente_id).order_by(MovimientoCtaCte.fecha.desc()).all()
#    # -----------------------------------------------------------------
#    
#    saldo_actual = sum(m.monto for m in movimientos)
#    cajas = Caja.query.all()
#    hoy = get_argentina_time().date()
#    
#    return render_template('admin/cta_cte_detalle.html', 
#                           cliente=cliente, movimientos=movimientos, 
#                           saldo=saldo_actual, cajas=cajas, hoy=hoy)
@admin_bp.route('/cta-cte/<int:cliente_id>')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def detalle_cta_cte(cliente_id):
    cliente = Cliente.query.get_or_404(cliente_id)
    
    # --- CAPTURA DEL FILTRO DE SUCURSAL ---
    f_sucursal = request.args.get('sucursal_id', type=int)
    
    # 1. Filtro Estricto de Movimientos por Sucursal
    query_m = MovimientoCtaCte.query.filter_by(cliente_id=cliente_id)
    
    #if current_user.rol == 'admin':
    if current_user.rol in ['admin', 'vendedor']:
        # El Admin NO ve ventas ni cobros de otros locales
        query_m = query_m.filter_by(sucursal_id=current_user.sucursal_id)
        f_sucursal = current_user.sucursal_id # Sincronizamos el ID para la lógica de cajas
    elif f_sucursal:
        # El Superadmin filtra por la sucursal elegida en el selector
        query_m = query_m.filter_by(sucursal_id=f_sucursal)
    
    movimientos = query_m.order_by(MovimientoCtaCte.fecha.desc()).all()

    # 2. Saldo calculado sobre la lista filtrada
    saldo_actual = sum(m.monto for m in movimientos)
    
    # 3. Preparación de variables para el Template (Filtros y Cobranza)
    sucursales = Sucursal.query.filter_by(activo=True).all()

    # Lógica de Cajas: 
    # Si hay una sucursal filtrada (o es Admin), traemos solo las cajas de esa sucursal.
    if f_sucursal:
        cajas = Caja.query.filter_by(sucursal_id=f_sucursal).all()
    else:
        # Si el Superadmin está en vista "Global", usamos sucursal_filter (que trae las de su local o todas según el util)
        cajas = sucursal_filter(Caja.query, Caja).all()

       # Solo cajas físicas y cuentas virtuales ACTIVAS (Sucursal + Globales)
    cajas = obtener_cajas_sucursal(sucursal_id=f_sucursal, solo_activas=True)
    
    hoy = get_argentina_time().date()
    
    return render_template('admin/cta_cte_detalle.html', 
                           cliente=cliente, 
                           movimientos=movimientos, 
                           saldo=saldo_actual, 
                           cajas=cajas, 
                           sucursales=sucursales, # Enviamos para el selector de sucursal
                           f_sucursal=f_sucursal, # Enviamos para mantener el estado del selector
                           hoy=hoy)
    
    
@admin_bp.route('/proveedores/pago-compuesto/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def pago_compuesto_proveedor(id):
    prov = Proveedor.query.get_or_404(id)
    data = request.get_json()
    if not data:
        return jsonify({"status": "error", "message": "No se recibieron datos"}), 400

    items_pago = data.get('pagos', [])
    conciliaciones = data.get('conciliaciones', [])
    
    # Calculamos el total de la bolsa de pagos
    total_abonado = sum(float(item['monto']) for item in items_pago)

    try:
        # 1. CREAMOS EL MOVIMIENTO PADRE (En Cta Cte Proveedor)
        nuevo_mov_prov = MovimientoCtaCteProveedor(
            proveedor_id=id,
            monto=-total_abonado, 
            sucursal_id=current_user.sucursal_id,
            descripcion=f"Pago Compuesto ({len(items_pago)} medios)",
            referencia=f"OP-{int(datetime.now().timestamp())}"
        )
        db.session.add(nuevo_mov_prov)
        db.session.flush() # Obtenemos el ID para los hijos

        # 2. PROCESAMOS LOS MEDIOS DE PAGO (Hijos)
        for item in items_pago:
            monto = float(item['monto'])
            medio = item['medio']
            caja_id = item.get('caja_id')

            # Descontamos de Caja/Banco (Si no es cheque, o para registrar la salida del valor)
            caja = Caja.query.get(caja_id)
            if caja:
                caja.saldo_actual -= monto
                mov_f = MovimientoFinanciero(
                    caja_id=caja.id, 
                    monto=monto, 
                    tipo='EGRESO',
                    motivo=f"Pago a Prov: {prov.razon_social}",
                    metodo_detalle=medio, 
                    pago_maestro=nuevo_mov_prov, # <--- VÍNCULO CORREGIDO (v3.2)
                    usuario_id=current_user.id
                )
                db.session.add(mov_f)
            
            # Si es cheque de terceros, lo vinculamos
            if medio == 'CHEQUE_TERCEROS':
                ch = Cheque.query.get(item['cheque_id'])
                if ch:
                    ch.estado = 'ENTREGADO'
                    ch.proveedor_id = id
                    ch.pago_maestro = nuevo_mov_prov # <--- VÍNCULO CORREGIDO (v3.2)

        # 3. LÓGICA DE CONCILIACIÓN (Aplicar a facturas específicas)
        if conciliaciones:
            for conc in conciliaciones:
                compra_obj = Compra.query.get(conc['compra_id'])
                monto_imputar = float(conc['monto'])
                if compra_obj:
                    compra_obj.total_pagado += monto_imputar
                    # Si el saldo llega a 0, marcamos como pagada
                    if (compra_obj.total - compra_obj.total_pagado) <= 0.01:
                        compra_obj.esta_pagada = True

        db.session.commit()
        return jsonify({"status": "ok", "movimiento_id": nuevo_mov_prov.id})

    except Exception as e:
        db.session.rollback()
        print(f"Error en Pago Proveedor: {str(e)}") # Esto saldrá en tu consola
        return jsonify({"status": "error", "message": str(e)}), 500    
    

@admin_bp.route('/cta-cte/pago/<int:cliente_id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def registrar_pago(cliente_id):
    # --- CAPTURA DE DATOS DEL FORMULARIO ---
    try:
        monto = float(request.form.get('monto') or 0)
    except (TypeError, ValueError):
        monto = 0.0

    if monto <= 0:
        flash("Error: El monto del cobro debe ser mayor a cero.", "danger")
        return redirect(url_for('admin.detalle_cta_cte', cliente_id=cliente_id))

    caja_id = request.form.get('caja_id')
    medio = (request.form.get('medio_pago') or 'EFECTIVO').strip()
    medio_upper = medio.upper()

    # Datos opcionales de Tarjeta de Crédito (el recargo NO impacta en Cta. Cte. ni en Caja/Cuentas Virtuales)
    es_tarjeta_credito = (
        'CREDITO' in medio_upper
        or 'CRÉDITO' in medio_upper
        or medio_upper == 'TARJETA'
    )
    try:
        cuotas = int(request.form.get('cuotas') or 1)
    except (TypeError, ValueError):
        cuotas = 1
    if cuotas < 1:
        cuotas = 1

    # Se recibe el recargo solo por referencia del formulario, pero NUNCA se suma al monto contable
    _recargo_pct = request.form.get('recargo')  # Ignorado deliberadamente para Cta. Cte. y Caja

    descripcion_form = (request.form.get('descripcion') or '').strip()
    if es_tarjeta_credito:
        texto_cuotas = f" ({cuotas} cuota{'s' if cuotas != 1 else ''})"
        descripcion = descripcion_form if descripcion_form else f"Cobranza en {medio}{texto_cuotas}"
        metodo_detalle = f"{medio}{texto_cuotas}"
    else:
        descripcion = descripcion_form or f"Cobranza en {medio}"
        metodo_detalle = medio

    # 1. Validamos caja/cuenta (activa, propia de su sucursal o global)
    caja_destino = obtener_caja_autorizada(caja_id)
    if not caja_destino:
        flash("Error: Debe seleccionar una caja o cuenta activa y válida de su sucursal o global.", "danger")
        return redirect(url_for('admin.detalle_cta_cte', cliente_id=cliente_id))

    sucursal_mov = current_user.sucursal_id or caja_destino.sucursal_id

    # 2. Registrar el movimiento en la Cuenta Corriente del Cliente (Resta deuda SIN recargo)
    nuevo_pago = MovimientoCtaCte(
        cliente_id=cliente_id,
        sucursal_id=sucursal_mov,
        monto=-monto,  # Valor negativo para restar del saldo del cliente (solo capital neto)
        tipo='PAGO',
        descripcion=descripcion
    )
    db.session.add(nuevo_pago)

    # 3. Registrar la entrada de dinero en la Caja / Cuenta Virtual SELECCIONADA (SIN recargo)
    cliente = Cliente.query.get(cliente_id)
    nombre_cliente = cliente.razon_social if cliente else f"ID #{cliente_id}"

    mov_fina = MovimientoFinanciero(
        caja_id=caja_destino.id,
        monto=monto,  # Solo el capital neto, sin recargo por tarjeta
        tipo='INGRESO',
        motivo=f"Cobranza Cliente: {nombre_cliente}",
        metodo_detalle=metodo_detalle,
        usuario_id=current_user.id
    )

    # Actualizamos el saldo de la caja o cuenta virtual elegida (sin recargo)
    caja_destino.saldo_actual = (caja_destino.saldo_actual or 0.0) + monto
    db.session.add(mov_fina)

    # 4. SI ES UN CHEQUE: Creamos el registro en la cartera con sucursal y caja asociadas
    if medio_upper == 'CHEQUE':
        vencimiento_str = request.form.get('ch_vencimiento')
        if not vencimiento_str:
            db.session.rollback()
            flash("Error: Debe indicar la fecha de vencimiento del cheque.", "danger")
            return redirect(url_for('admin.detalle_cta_cte', cliente_id=cliente_id))

        try:
            fecha_venc = datetime.strptime(vencimiento_str, '%Y-%m-%d').date()
        except ValueError:
            db.session.rollback()
            flash("Error: Formato de fecha de vencimiento de cheque inválido.", "danger")
            return redirect(url_for('admin.detalle_cta_cte', cliente_id=cliente_id))

        banco = (request.form.get('ch_banco') or '').strip().upper()
        numero = (request.form.get('ch_numero') or '').strip()
        emisor = (request.form.get('ch_emisor') or '').strip().upper() or (nombre_cliente.upper() if cliente else "EL CLIENTE")

        nuevo_cheque = Cheque(
            banco=banco,
            numero=numero,
            emisor=emisor,
            monto=monto,
            fecha_vencimiento=fecha_venc,
            tipo=request.form.get('ch_tipo') or 'FISICO',
            cliente_id=cliente_id,
            sucursal_id=sucursal_mov,
            caja_id=caja_destino.id,
            estado='EN_CARTERA'
        )
        db.session.add(nuevo_cheque)

    db.session.commit()
    flash(f"Cobranza de ${monto:,.2f} registrada con éxito en {caja_destino.nombre}.", "success")
    return redirect(url_for('admin.detalle_cta_cte', cliente_id=cliente_id))



from datetime import datetime
from flask import request, jsonify
from flask_login import login_required, current_user
# Asegúrate de tener importados: db, Cliente, Venta, Caja, Cheque, MovimientoFinanciero, MovimientoCtaCteCliente

@admin_bp.route('/cta-cte/pago-compuesto/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def pago_compuesto_cliente(id):
    cliente = Cliente.query.get_or_404(id)
    data = request.get_json() or {}
    items_cobro = data.get('pagos', [])
    conciliaciones = data.get('conciliaciones', [])

    total_cobrado = 0.0
    detalles_resumen = []
    sucursal_mov_fallback = current_user.sucursal_id

    try:
        # -------------------------------------------------------------
        # 1. PROCESAR MEDIOS DE COBRO
        # -------------------------------------------------------------
        for p in items_cobro:
            try:
                monto_item = float(p.get('monto', 0) or 0)
            except (TypeError, ValueError):
                monto_item = 0.0

            if monto_item <= 0:
                continue

            total_cobrado = round(total_cobrado + monto_item, 2)
            medio = str(p.get('medio', '') or '').strip().upper()
            caja_id = p.get('caja_id')

            # --- CASO A: RETENCIONES SUFRIDAS ---
            if medio == 'RETENCION':
                datos_ret = p.get('retencion_data', {}) or {}
                tipo_ret = datos_ret.get('tipo', 'RETENCION')
                nro_cert = datos_ret.get('numero', 'S/N')

                # Detalle para el recibo (no impacta caja ni MovimientoFinanciero)
                detalles_resumen.append(f"RETENCION {tipo_ret} (Cert: #{nro_cert}): ${monto_item:,.2f}")

            # --- CASO B: CHEQUES DE TERCEROS (CARTERA) ---
            elif 'CHEQUE' in medio:
                datos_ch = p.get('cheque_data', {}) or {}

                caja = None
                if caja_id:
                    caja = obtener_caja_autorizada(caja_id)
                    if not caja:
                        db.session.rollback()
                        return jsonify({
                            "status": "error",
                            "message": "La caja o cartera seleccionada para el cheque está inactiva o no pertenece a su sucursal."
                        }), 400
                    if not sucursal_mov_fallback and caja.sucursal_id:
                        sucursal_mov_fallback = caja.sucursal_id

                venc_str = datos_ch.get('vencimiento')
                if not venc_str:
                    db.session.rollback()
                    return jsonify({
                        "status": "error",
                        "message": "Falta la fecha de vencimiento del cheque."
                    }), 400

                # Preparación de atributos base del Cheque
                ch_kwargs = {
                    'banco': (datos_ch.get('banco') or '').strip().upper(),
                    'numero': str(datos_ch.get('numero') or '').strip(),
                    'emisor': (datos_ch.get('emisor') or cliente.razon_social or 'EL CLIENTE').strip().upper(),
                    'monto': monto_item,
                    'fecha_vencimiento': datetime.strptime(venc_str, '%Y-%m-%d').date(),
                    'tipo': datos_ch.get('tipo') or 'FISICO',
                    'cliente_id': id,
                    'estado': 'EN_CARTERA'
                }

                # Vinculación segura de atributos adicionales si existen en tu modelo
                if hasattr(Cheque, 'caja_id') and caja:
                    ch_kwargs['caja_id'] = caja.id
                if hasattr(Cheque, 'origen'):
                    ch_kwargs['origen'] = 'TERCERO'
                if hasattr(Cheque, 'tipo_origen'):
                    ch_kwargs['tipo_origen'] = 'TERCERO'
                if hasattr(Cheque, 'es_propio'):
                    ch_kwargs['es_propio'] = False
                if hasattr(Cheque, 'activo'):
                    ch_kwargs['activo'] = True
                if hasattr(Cheque, 'sucursal_id'):
                    ch_kwargs['sucursal_id'] = current_user.sucursal_id or (caja.sucursal_id if caja else None)

                nuevo_ch = Cheque(**ch_kwargs)
                db.session.add(nuevo_ch)
                detalles_resumen.append(f"CHEQUE {nuevo_ch.banco} N°{nuevo_ch.numero}: ${monto_item:,.2f}")

                # Si el cheque ingresa a una caja/cartera seleccionada
                if caja:
                    caja.saldo_actual = (caja.saldo_actual or 0.0) + monto_item
                    mov_f = MovimientoFinanciero(
                        caja_id=caja.id,
                        monto=monto_item,
                        tipo='INGRESO',
                        motivo=f"Cobranza Cliente: {cliente.razon_social} (Cheque {nuevo_ch.numero})",
                        metodo_detalle='CHEQUE',
                        usuario_id=current_user.id
                    )
                    db.session.add(mov_f)

            # --- CASO C: EFECTIVO, TRANSFERENCIA, DÉBITO, TARJETA DE CRÉDITO, ETC. ---
            else:
                # Si es tarjeta de crédito, el recargo del Posnet NO se suma a Cta. Cte. ni a Caja/Cuenta Virtual
                es_tarjeta_credito = (
                    'CREDITO' in medio
                    or 'CRÉDITO' in medio
                    or medio == 'TARJETA'
                )
                datos_tarjeta = p.get('tarjeta_data', {}) or {}
                cuotas_raw = p.get('cuotas') if p.get('cuotas') is not None else datos_tarjeta.get('cuotas', 1)
                try:
                    cuotas = int(cuotas_raw or 1)
                except (TypeError, ValueError):
                    cuotas = 1
                if cuotas < 1:
                    cuotas = 1

                # Se ignora cualquier campo 'recargo' / 'recargo_pct' para el impacto contable en Cta. Cte. y Caja
                _recargo_ignorado = p.get('recargo') or datos_tarjeta.get('recargo')

                if es_tarjeta_credito:
                    texto_cuotas = f" ({cuotas} cuota{'s' if cuotas != 1 else ''})"
                    etiqueta_medio = f"{medio}{texto_cuotas}"
                else:
                    etiqueta_medio = medio

                caja = None
                if caja_id:
                    caja = obtener_caja_autorizada(caja_id)
                    if not caja:
                        db.session.rollback()
                        return jsonify({
                            "status": "error",
                            "message": "La caja o cuenta virtual seleccionada está inactiva o no pertenece a su sucursal."
                        }), 400
                    if not sucursal_mov_fallback and caja.sucursal_id:
                        sucursal_mov_fallback = caja.sucursal_id

                if caja:
                    caja.saldo_actual = (caja.saldo_actual or 0.0) + monto_item
                    mov_f = MovimientoFinanciero(
                        caja_id=caja.id,
                        monto=monto_item,  # Solo capital neto, sin recargo por tarjeta
                        tipo='INGRESO',
                        motivo=f"Cobranza Cliente: {cliente.razon_social} ({etiqueta_medio})",
                        metodo_detalle=etiqueta_medio,
                        usuario_id=current_user.id
                    )
                    db.session.add(mov_f)

                detalles_resumen.append(f"{etiqueta_medio}: ${monto_item:,.2f}")

        # -------------------------------------------------------------
        # 2. CONCILIACIÓN / APLICACIÓN A FACTURAS PENDIENTES
        # -------------------------------------------------------------
        #for conc in conciliaciones:
        #    venta_id = conc.get('venta_id')
        #    try:
        #        monto_aplicado = float(conc.get('monto_aplicado', 0) or 0)
        #    except (TypeError, ValueError):
        #        monto_aplicado = 0.0

        #    if venta_id and monto_aplicado > 0:
        #        venta_obj = Venta.query.get(venta_id)
        #        if venta_obj:
        #            venta_obj.total_pagado = round((venta_obj.total_pagado or 0) + monto_aplicado, 2)
#
        #            saldo_restante = round(venta_obj.total - venta_obj.total_pagado, 2)
        #            if saldo_restante <= 0:
        #                venta_obj.estado = 'PAGADA'
        #            else:
        #                venta_obj.estado = 'PARCIAL'

        # -------------------------------------------------------------
        # 2. CONCILIACIÓN / APLICACIÓN A FACTURAS PENDIENTES
        # -------------------------------------------------------------
        for conc in conciliaciones:
            venta_id = conc.get('venta_id')
            monto_aplicado = float(conc.get('monto_aplicado', 0))

            if venta_id and monto_aplicado > 0:
                venta_obj = Venta.query.get(venta_id)
                if venta_obj:
                    venta_obj.total_pagado = round((venta_obj.total_pagado or 0) + monto_aplicado, 2)
                    
                    saldo_restante = round((venta_obj.total or 0) - venta_obj.total_pagado, 2)
                    if saldo_restante <= 0.01:
                        venta_obj.estado = 'PAGADA'
                        venta_obj.esta_pagada = True
                    else:
                        venta_obj.estado = 'PARCIAL'
                        venta_obj.esta_pagada = False
        # -------------------------------------------------------------
        # 3. REGISTRO EN CUENTA CORRIENTE DEL CLIENTE (SIN RECARGO)
        # -------------------------------------------------------------
        if total_cobrado > 0:
            desc_pago = "Cobranza recibida: " + " | ".join(detalles_resumen)

            mov_c = MovimientoCtaCte(
                cliente_id=cliente.id,
                monto=-total_cobrado,  # Resta la deuda del cliente (solo capital neto)
                tipo='PAGO',
                sucursal_id=sucursal_mov_fallback,
                descripcion=desc_pago
            )
            db.session.add(mov_c)

        db.session.commit()
        return jsonify({"status": "ok", "message": "Cobranza registrada exitosamente."})

    except Exception as e:
        db.session.rollback()
        import traceback
        print("Error en cobranza parcial/compuesta:", traceback.format_exc())
        return jsonify({"status": "error", "message": str(e)}), 500
    

@admin_bp.route('/reportes/morosidad')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def reporte_morosidad():
    try:
        # 1. Parámetros de filtro y fecha actual
        filtro = request.args.get('filtro', 'vencidas')  # 'vencidas' o 'proximas'
        hoy = get_argentina_time().date()

        # 2. Consulta base con filtro opcional por sucursal para admin y vendedor
        query_v = Venta.query.options(joinedload(Venta.cliente))

        if current_user.rol in ['admin', 'vendedor']:
            query_v = query_v.filter(Venta.sucursal_id == current_user.sucursal_id)

        ventas_todas = query_v.all()

        # 2.b. Total devuelto en Cuenta Corriente por cada venta (cubre devoluciones históricas y nuevas)
        devs_cta_query = db.session.query(
            MovimientoCtaCte.venta_id,
            func.sum(func.abs(MovimientoCtaCte.monto))
        ).filter(
            MovimientoCtaCte.venta_id.isnot(None),
            MovimientoCtaCte.tipo == 'DEVOLUCION'
        ).group_by(MovimientoCtaCte.venta_id).all()

        devs_por_venta = {
            vid: round(float(monto or 0.0), 2)
            for vid, monto in devs_cta_query
        }

        # 2.c. Saldo neto real en Cuenta Corriente por cliente (en la sucursal del usuario o global)
        saldos_cta_query = db.session.query(
            MovimientoCtaCte.cliente_id,
            func.sum(MovimientoCtaCte.monto)
        )
        if current_user.rol in ['admin', 'vendedor']:
            saldos_cta_query = saldos_cta_query.filter(
                MovimientoCtaCte.sucursal_id == current_user.sucursal_id
            )
        saldos_cta_por_cliente = {
            cid: round(float(monto or 0.0), 2)
            for cid, monto in saldos_cta_query.group_by(MovimientoCtaCte.cliente_id).all()
        }

        reporte = []
        total_deuda_filtro = 0.0

        for v in ventas_todas:
            # Si ya figura marcada como pagada/saldada, ignorar
            if getattr(v, 'esta_pagada', False):
                continue

            # Si el cliente tiene cuenta corriente y su saldo neto actual es <= 0, no debe nada
            if v.cliente_id and v.cliente_id in saldos_cta_por_cliente:
                if saldos_cta_por_cliente[v.cliente_id] <= 0.01:
                    continue

            # PROTECCIÓN 1: Evitar None en total, total_pagado y descontar devoluciones en Cta. Cte.
            tot = float(v.total or 0.0)
            pag = float(v.total_pagado or 0.0)
            dev_v = devs_por_venta.get(v.id, 0.0)
            saldo = round(tot - pag - dev_v, 2)

            # Si ya está saldada o cubierta por devoluciones, ignorar
            if saldo <= 0.01:
                continue

            # PROTECCIÓN 2: Manejo de fechas seguro
            if not v.fecha:
                continue

            if hasattr(v.fecha, 'date'):
                fecha_venta = v.fecha.date()
            else:
                fecha_venta = v.fecha

            dias_pasados = (hoy - fecha_venta).days

            # Categorización a 30 días
            es_vencida = dias_pasados > 30

            # PROTECCIÓN 3: Si no tiene cliente o es None
            nombre_cliente = v.cliente.razon_social if v.cliente else 'Consumidor Final / Sin Cliente'

            # Aplicamos el filtro de la vista
            if (filtro == 'vencidas' and es_vencida) or (filtro == 'proximas' and not es_vencida):
                reporte.append({
                    'venta': v,
                    'cliente': v.cliente,
                    'nombre_cliente': nombre_cliente,
                    'dias_pasados': dias_pasados,
                    'dias_excedidos': dias_pasados - 30 if es_vencida else 0,
                    'dias_restantes': 30 - dias_pasados if not es_vencida else 0,
                    'saldo': saldo
                })
                total_deuda_filtro += saldo

        # PROTECCIÓN 4: Ordenar usando 'nombre_cliente' (nunca es None)
        reporte.sort(key=lambda x: (x['nombre_cliente'], -x['dias_pasados']))

        return render_template('admin/reporte_morosidad.html',
                               reporte=reporte,
                               filtro=filtro,
                               total=round(total_deuda_filtro, 2),
                               hoy=hoy)

    except Exception as e:
        import traceback
        print("ERROR CRÍTICO EN REPORTE MOROSIDAD:", traceback.format_exc())
        flash(f"Error al generar reporte de morosidad: {str(e)}", "danger")
        return redirect(url_for('inventory.index'))
    
    
    
@admin_bp.route('/cta-cte/cobrar/<int:cliente_id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def cobrar_cta_cte_avanzado(cliente_id):
    monto = float(request.form.get('monto'))
    medio = request.form.get('medio_pago') # 'EFECTIVO', 'TRANSFERENCIA', 'CHEQUE'
    
    # 1. Creamos el movimiento en la cuenta corriente del cliente (Resta deuda)
    nuevo_mov_cliente = MovimientoCtaCte(
        cliente_id=cliente_id,
        monto=-monto, # Negativo porque descuenta deuda
        tipo='PAGO',
        descripcion=f"Cobranza en {medio}"
    )
    db.session.add(nuevo_mov_cliente)

    # 2. Registramos la entrada de dinero en Tesorería
    if medio == 'EFECTIVO':
        caja = Caja.query.filter_by(sucursal_id=current_user.sucursal_id, tipo='FISICA').first()
    else:
        caja = Caja.query.filter_by(tipo='VIRTUAL').first()

    if caja:
        mov_financiero = MovimientoFinanciero(
            caja_id=caja.id,
            monto=monto,
            tipo='INGRESO',
            motivo=f"Cobranza Cta. Cte. - Cliente ID: {cliente_id}",
            metodo_detalle=medio,
            usuario_id=current_user.id
        )
        caja.saldo_actual += monto
        db.session.add(mov_financiero)

    # 3. Si es Cheque, lo guardamos en la cartera
    if medio == 'CHEQUE':
        nuevo_cheque = Cheque(
            banco=request.form.get('banco'),
            numero=request.form.get('nro_cheque'),
            monto=monto,
            fecha_vencimiento=datetime.strptime(request.form.get('vencimiento'), '%Y-%m-%d'),
            tipo=request.form.get('tipo_cheque'),
            cliente_id=cliente_id
        )
        db.session.add(nuevo_cheque)

    db.session.commit()
    flash("Cobranza registrada y fondos acreditados en Tesorería", "success")
    return redirect(url_for('admin.detalle_cta_cte', cliente_id=cliente_id))


from datetime import datetime

@admin_bp.route('/cta-cte/facturar-remito/<int:venta_id>')
@login_required
@roles_required('admin', 'superadmin')
def facturar_remito_cta(venta_id):
    venta = Venta.query.get_or_404(venta_id)
    venta.estado_arca = 'FACTURADO'
    db.session.commit()
    flash(f"Remito #{venta_id} marcado como Facturado", "success")
    # Volvemos al detalle de la cuenta corriente del cliente
    return redirect(url_for('admin.detalle_cta_cte', cliente_id=venta.cliente_id))

@admin_bp.route('/cta-cte/editar-fecha/<int:venta_id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def editar_fecha_remito_cta(venta_id):
    venta = Venta.query.get_or_404(venta_id)
    nueva_fecha_str = request.form.get('nueva_fecha')
    
    # Convertimos la fecha del formulario (HTML datetime-local)
    nueva_fecha = datetime.strptime(nueva_fecha_str, '%Y-%m-%dT%H:%M')
    venta.fecha = nueva_fecha
    
    # También actualizamos la fecha del movimiento en la Cta Cte para que coincidan
    movimiento = MovimientoCtaCte.query.filter_by(venta_id=venta_id).first()
    if movimiento:
        movimiento.fecha = nueva_fecha
        
    db.session.commit()
    flash(f"Fecha del Remito #{venta_id} actualizada", "info")
    return redirect(url_for('admin.detalle_cta_cte', cliente_id=venta.cliente_id))

import requests
from bs4 import BeautifulSoup

@admin_bp.route('/api/arca/consultar/<cuit>')
@login_required
def consultar_cuit_arca(cuit):
    cuit = cuit.replace("-", "").strip()
    
    if len(cuit) != 11:
        return jsonify({"status": "error", "message": "CUIT inválido."}), 400

    try:
        # Usamos un servicio de consulta de CUITs más abierto (API de Jidoka o similares)
        # Este servicio es gratuito y muy usado en Argentina para pruebas
        url = f"https://afip.jidoka.com.ar/api/v1/cuits/{cuit}"
        
        response = requests.get(url, timeout=10)
        
        if response.status_code == 200:
            data = response.json()
            
            # Extraemos los datos según la estructura de esta API
            razon_social = data.get('nombre', 'Nombre no encontrado')
            
            # Detectamos la condición de IVA
            # La API suele devolver un campo 'tipo' o 'estado'
            tipo_persona = data.get('tipo', '').upper()
            condicion = "Consumidor Final"
            
            if "INSCRIPTO" in tipo_persona:
                condicion = "Responsable Inscripto"
            elif "MONOTRIBUTO" in tipo_persona:
                condicion = "Monotributista"
            elif "EXENTO" in tipo_persona:
                condicion = "Exento"

            return jsonify({
                "status": "ok",
                "datos": {
                    "razon_social": razon_social,
                    "condicion_iva": condicion,
                    "cuit": cuit
                }
            })
        
        elif response.status_code == 404:
            return jsonify({"status": "error", "message": "El CUIT no existe en el padrón de AFIP."}), 404
        else:
            # Si el servicio falla, devolvemos un error controlado para que cargues manual
            return jsonify({"status": "error", "message": "Servidor de padrón ocupado. Ingrese los datos manualmente."}), 503

    except Exception as e:
        print(f"Error ARCA: {str(e)}")
        return jsonify({"status": "error", "message": "No hay conexión con el padrón nacional."}), 500
    
    
    
 # Asegúrate de importar CategoriaMovimiento

@admin_bp.route('/tesoreria')
@login_required
@roles_required('admin', 'superadmin')
def tesoreria_dashboard():
    asegurar_columna_activo_caja()
    desde_str = request.args.get('desde')
    hasta_str = request.args.get('hasta')
    estado_filtro = request.args.get('estado', 'todas').strip().lower()

    if desde_str and hasta_str:
        desde = datetime.strptime(desde_str, '%Y-%m-%d')
        hasta = datetime.strptime(hasta_str + " 23:59:59", '%Y-%m-%d %H:%M:%S')
    else:
        hoy = get_argentina_time().date()
        desde = datetime.combine(hoy, datetime.min.time())
        hasta = datetime.combine(hoy, datetime.max.time())

    fisicas = obtener_cajas_sucursal(tipo='FISICA', solo_activas=False)
    virtuales = obtener_cajas_sucursal(tipo='VIRTUAL', solo_activas=False)

    def cumple_estado(c):
        esta_activa = True if getattr(c, 'activo', True) is None else bool(c.activo)
        if estado_filtro == 'activas':
            return esta_activa
        if estado_filtro == 'inactivas':
            return not esta_activa
        return True

    fisicas = [c for c in fisicas if cumple_estado(c)]
    virtuales = [v for v in virtuales if cumple_estado(v)]
    todas_cajas = fisicas + virtuales

    flujo_cajas = {}
    for caja in todas_cajas:
        movs = MovimientoFinanciero.query.filter(
            MovimientoFinanciero.caja_id == caja.id,
            MovimientoFinanciero.fecha.between(desde, hasta)
        ).all()

        ing = sum(m.monto for m in movs if m.tipo == 'INGRESO')
        egr = sum(m.monto for m in movs if m.tipo == 'EGRESO')

        flujo_cajas[caja.id] = {
            'ingresos': ing,
            'egresos': egr,
            'neto': ing - egr
        }

    ingresos_p = sum(item['ingresos'] for item in flujo_cajas.values())
    egresos_p = sum(item['egresos'] for item in flujo_cajas.values())

    lista_categorias = CategoriaMovimiento.query.order_by(CategoriaMovimiento.nombre).all()
    sucursales_todas = Sucursal.query.filter_by(activo=True).all()
    total_efectivo = sum(c.saldo_actual for c in fisicas if c.activo is not False)
    total_virtual = sum(v.saldo_actual for v in virtuales if v.activo is not False)

    return render_template('admin/tesoreria.html',
                           fisicas=fisicas, virtuales=virtuales,
                           flujo_cajas=flujo_cajas,
                           categorias=lista_categorias,
                           total_efectivo=total_efectivo, total_virtual=total_virtual,
                           ingresos_p=ingresos_p, egresos_p=egresos_p,
                           sucursales_todas=sucursales_todas,
                           estado_filtro=estado_filtro,
                           filtros={'desde': desde_str, 'hasta': hasta_str, 'estado': estado_filtro})
    
    
@admin_bp.route('/tesoreria/caja/<int:id>')
@login_required
@roles_required('admin', 'superadmin')
def detalle_caja(id):
    caja = Caja.query.get_or_404(id)
    
    # 1. Capturamos los filtros de la URL
    fecha_desde = request.args.get('desde')
    fecha_hasta = request.args.get('hasta')
    busqueda = request.args.get('q', '').strip()

    # 2. Consulta base filtrada por la caja actual
    query = MovimientoFinanciero.query.filter_by(caja_id=id)

    # 3. Filtro por Fecha
    if fecha_desde:
        query = query.filter(MovimientoFinanciero.fecha >= datetime.strptime(fecha_desde, '%Y-%m-%d'))
    if fecha_hasta:
        # Agregamos 23:59:59 para que incluya todo el día final
        query = query.filter(MovimientoFinanciero.fecha <= datetime.strptime(fecha_hasta + " 23:59:59", '%Y-%m-%d %H:%M:%S'))

    # 4. Filtro por Descripción / Concepto (Campo 'motivo' en tu modelo)
    if busqueda:
        # Buscamos en el motivo o concepto del movimiento
        query = query.filter(MovimientoFinanciero.motivo.ilike(f"%{busqueda}%"))

    # 5. Ejecutar la consulta (quitamos el limit si hay filtros, o lo dejamos por defecto)
    if not (fecha_desde or fecha_hasta or busqueda):
        movimientos = query.order_by(MovimientoFinanciero.fecha.desc()).limit(100).all()
    else:
        movimientos = query.order_by(MovimientoFinanciero.fecha.desc()).all()

    return render_template('admin/caja_detalle.html', 
                           caja=caja, 
                           movimientos=movimientos,
                           fecha_desde=fecha_desde,
                           fecha_hasta=fecha_hasta,
                           busqueda=busqueda)
    
    

@admin_bp.route('/tesoreria/nueva', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def nueva_caja():
    # Solo admin o superadmin pueden crear cajas
    if current_user.rol not in ['admin', 'superadmin']:
        flash("No tiene permisos para crear cuentas.", "danger")
        return redirect(url_for('inventory.index'))

    # --- LÓGICA DE ASIGNACIÓN DE SUCURSAL (CON SOPORTE GLOBAL) ---
    if current_user.rol == 'admin':
        # El administrador de sucursal siempre asigna a la SUYA
        id_sucursal_destino = current_user.sucursal_id
    else:
        # El Superadmin puede elegir una sucursal específica o dejarlo vacío (Global)
        sid = request.form.get('sucursal_id')
        # Si sid es una cadena vacía "", guardamos None para que sea Global
        id_sucursal_destino = int(sid) if sid and sid != "" else None

    nueva = Caja(
        nombre=request.form.get('nombre').upper(),
        tipo=request.form.get('tipo'), # 'FISICA' o 'VIRTUAL'
        sucursal_id=id_sucursal_destino, # Guardará el ID o None (Global)
        saldo_actual=0.0,
        #activo=True # Aseguramos que inicie activa
    )
    
    db.session.add(nueva)
    db.session.commit()
    
    msg = f"Cuenta '{nueva.nombre}' habilitada correctamente."
    if id_sucursal_destino is None:
        msg = f"Cuenta Global '{nueva.nombre}' habilitada para todas las sedes."
        
    flash(msg, "success")
    return redirect(url_for('admin.tesoreria_dashboard'))



@admin_bp.route('/tesoreria/estado/<int:id>', methods=['GET', 'POST'])
@login_required
@roles_required('admin', 'superadmin')
def toggle_caja(id):
    asegurar_columna_activo_caja()
    caja = Caja.query.get_or_404(id)
    rol = (getattr(current_user, 'rol', '') or '').strip().lower()

    if rol != 'superadmin':
        if not current_user.sucursal_id or caja.sucursal_id != current_user.sucursal_id:
            flash("Acceso denegado: Solo el Superadmin puede inactivar cuentas globales o de otras sucursales.", "danger")
            return redirect(url_for('admin.tesoreria_dashboard'))

    activo_actual = getattr(caja, 'activo', True)
    esta_activa = True if activo_actual is None else bool(activo_actual)
    saldo_actual = round(float(caja.saldo_actual or 0.0), 2)

    if esta_activa and abs(saldo_actual) > 0.01:
        flash(
            f"No se puede inactivar '{caja.nombre}' porque tiene un saldo de ${saldo_actual:,.2f}. "
            f"Realizá una transferencia o ajuste a $0.00 primero.",
            "warning"
        )
        return redirect(url_for('admin.tesoreria_dashboard'))

    caja.activo = not esta_activa
    db.session.commit()

    estado = "activada" if caja.activo else "inactivada"
    flash(f"La cuenta '{caja.nombre}' ha sido {estado}.", "info")
    return redirect(url_for('admin.tesoreria_dashboard'))


#CHEQUES EN CARTERA

#@admin_bp.route('/cheques')
#@login_required
#@roles_required('admin', 'superadmin')
#def cartera_cheques():
#    hoy = date.today()
    # Solo mostramos los que están físicamente en la empresa
    #cheques = Cheque.query.filter_by(estado='EN_CARTERA').order_by(Cheque.fecha_vencimiento.asc()).all()
#    cheques = Cheque.query.order_by(Cheque.fecha_vencimiento.asc()).all()
    # Traemos todas las cajas (físicas y virtuales) para que elijas destino
#    cajas = Caja.query.all()
    
#    return render_template('admin/cheques.html', cheques=cheques, hoy=hoy, cajas=cajas)

# CHEQUES EN CARTERA (CON FILTROS DE TIPO Y SUCURSAL)
# CHEQUES EN CARTERA (CON FILTROS DE TIPO Y SUCURSAL)
@admin_bp.route('/cheques')
@login_required
@roles_required('admin', 'superadmin')
def cartera_cheques():
    hoy = date.today()

    # 1. Captura de filtros
    f_tipo = request.args.get('tipo')           # 'FISICO' vs 'ECHEQ'
    f_sucursal = request.args.get('sucursal_id', type=int)
    f_estado = request.args.get('estado')

    # Si es admin de sucursal, restringir a su local
    if current_user.rol == 'admin':
        f_sucursal = current_user.sucursal_id

    # 2. Consulta Base limpia
    query = Cheque.query

    # 3. Aplicar Filtro de Tipo (Físico vs E-Cheq)
    if f_tipo:
        query = query.filter(Cheque.tipo == f_tipo)

    # 4. Aplicar Filtro de Sucursal (sin ocultar cheques de Cta. Cte. ni Carga Manual)
    if f_sucursal:
        query = query.outerjoin(Venta, Cheque.venta_id == Venta.id)
        if hasattr(Cheque, 'sucursal_id'):
            condiciones_sucursal = [
                Cheque.sucursal_id == f_sucursal,
                and_(Cheque.sucursal_id.is_(None), Venta.sucursal_id == f_sucursal),
                and_(Cheque.sucursal_id.is_(None), Cheque.venta_id.is_(None))
            ]
        else:
            condiciones_sucursal = [
                Venta.sucursal_id == f_sucursal,
                Cheque.venta_id.is_(None)
            ]
        query = query.filter(or_(*condiciones_sucursal))

    # 5. Aplicar Filtro de Estado
    if f_estado:
        query = query.filter(Cheque.estado == f_estado)

    cheques = query.order_by(Cheque.fecha_vencimiento.asc()).all()

    # Cajas disponibles según permisos (solo activas: sucursal + globales)
    cajas = obtener_cajas_sucursal(sucursal_id=f_sucursal, solo_activas=True)
    sucursales = Sucursal.query.filter_by(activo=True).all()

    return render_template('admin/cheques.html',
                           cheques=cheques,
                           hoy=hoy,
                           cajas=cajas,
                           sucursales=sucursales,
                           filtros={'tipo': f_tipo, 'sucursal_id': f_sucursal, 'estado': f_estado})



@admin_bp.route('/cheque/procesar/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def procesar_cheque_pro(id):
    ch = Cheque.query.get_or_404(id)
    caja_destino_id = request.form.get('caja_id')
    accion = request.form.get('accion') # 'DEPOSITO' o 'COBRO_EFECTIVO'
    
    caja_destino = Caja.query.get(caja_destino_id)
    
    # 1. El cheque sale de la "Caja Origen" (donde se recibió originalmente)
    # Buscamos la caja física de la sucursal donde se cargó el cheque
    usuario_que_cargo = Usuario.query.get(ch.venta_asociada.usuario_id) if ch.venta_id else current_user
    caja_origen = Caja.query.filter_by(sucursal_id=usuario_que_cargo.sucursal_id, tipo='FISICA').first()

    if caja_origen and caja_destino:
        # Restamos el valor del "papel" de la caja donde estaba guardado
        caja_origen.saldo_actual -= ch.monto
        
        # Sumamos el valor a la caja donde entra el dinero real
        caja_destino.saldo_actual += ch.monto
        
        # Registramos el movimiento financiero
        motivo = f"{accion}: Cheque {ch.banco} N° {ch.numero}"
        mov = MovimientoFinanciero(
            caja_id=caja_destino.id,
            monto=ch.monto,
            tipo='INGRESO',
            motivo=motivo,
            metodo_detalle='EFECTIVO' if accion == 'COBRO_EFECTIVO' else 'TRANSFERENCIA',
            usuario_id=current_user.id
        )
        db.session.add(mov)
        
        # 2. Cambiamos el estado del cheque
        ch.estado = 'DEPOSITADO' if accion == 'DEPOSITO' else 'COBRADO'
        
        db.session.commit()
        flash(f"Valor procesado: ${ch.monto} acreditados en {caja_destino.nombre}", "success")
    else:
        flash("Error: No se pudo identificar la caja de origen o destino.", "danger")

    return redirect(url_for('admin.cartera_cheques'))


@admin_bp.route('/cheque/cambiar-estado/<int:id>/<string:nuevo_estado>')
@login_required
@roles_required('admin', 'superadmin')
def cambiar_estado_cheque(id, nuevo_estado):
    ch = Cheque.query.get_or_404(id)
    ch.estado = nuevo_estado # 'DEPOSITADO' o 'ENTREGADO'
    db.session.commit()
    flash(f"El cheque de {ch.banco} fue marcado como {nuevo_estado}", "info")
    return redirect(url_for('admin.cartera_cheques'))


@admin_bp.route('/cheque/rechazar/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def rechazar_cheque(id):
    ch = Cheque.query.get_or_404(id)
    gastos_bancarios = float(request.form.get('gastos') or 0)

    total_a_reclamar = float(ch.monto or 0) + gastos_bancarios

    # 1. REVERSAR EN TESORERÍA (Si estaba depositado o cobrado)
    if ch.estado in ['DEPOSITADO', 'COBRADO']:
        ultimo_mov = MovimientoFinanciero.query.filter(
            MovimientoFinanciero.motivo.contains(str(ch.numero))
        ).order_by(MovimientoFinanciero.id.desc()).first()

        if ultimo_mov and ultimo_mov.caja_id:
            caja = Caja.query.get(ultimo_mov.caja_id)
            if caja:
                caja.saldo_actual -= float(ch.monto or 0)
                mov_egreso = MovimientoFinanciero(
                    caja_id=caja.id,
                    monto=float(ch.monto or 0),
                    tipo='EGRESO',
                    motivo=f"RECHAZO: Cheque {ch.banco} N° {ch.numero}",
                    metodo_detalle='CHEQUE',
                    usuario_id=current_user.id
                )
                db.session.add(mov_egreso)

    # 2. BUSCAR CLIENTE Y SUCURSAL ASOCIADOS AL CHEQUE
    venta_asoc = Venta.query.get(ch.venta_id) if getattr(ch, 'venta_id', None) else None
    cliente_id_final = ch.cliente_id or (venta_asoc.cliente_id if venta_asoc else None)
    sucursal_mov = (
        current_user.sucursal_id
        or getattr(ch, 'sucursal_id', None)
        or (venta_asoc.sucursal_id if venta_asoc else None)
    )

    # 3. CARGAR LA DEUDA AL CLIENTE SOLO SI TIENE CLIENTE ASOCIADO
    if cliente_id_final:
        nuevo_debito = MovimientoCtaCte(
            cliente_id=cliente_id_final,
            venta_id=ch.venta_id if getattr(ch, 'venta_id', None) else None,
            sucursal_id=sucursal_mov,
            monto=total_a_reclamar,
            tipo='DEUDA',
            descripcion=f"DÉBITO POR CHEQUE RECHAZADO N° {ch.numero} ({ch.banco})"
        )
        db.session.add(nuevo_debito)
        mensaje = f"Cheque N°{ch.numero} rechazado. Se cargó la deuda al cliente."
        categoria = "danger"
    else:
        mensaje = f"Cheque N°{ch.numero} marcado como RECHAZADO (no tenía cliente asociado para cargar deuda en Cta. Cte.)."
        categoria = "warning"

    # 4. ACTUALIZAR ESTADO
    ch.estado = 'RECHAZADO'

    db.session.commit()
    flash(mensaje, categoria)
    return redirect(url_for('admin.cartera_cheques'))



#MOVIMIENTO MANUALES DE CAJA O CTAS VIRTUALES 
@admin_bp.route('/tesoreria/movimiento-manual', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def movimiento_manual():
    caja_id = request.form.get('caja_id')
    tipo = request.form.get('tipo') # 'INGRESO' o 'EGRESO'
    monto = float(request.form.get('monto'))
    categoria_id = request.form.get('categoria_id')
    motivo = request.form.get('motivo')

    caja = Caja.query.get(caja_id)
    real_monto = monto if tipo == 'INGRESO' else -monto

    mov = MovimientoFinanciero(
        caja_id=caja.id,
        monto=monto,
        tipo=tipo,
        categoria_id=categoria_id,
        motivo=motivo,
        metodo_detalle='MANUAL',
        usuario_id=current_user.id
    )
    caja.saldo_actual += real_monto
    db.session.add(mov)
    db.session.commit()
    flash("Movimiento registrado correctamente", "success")
    return redirect(url_for('admin.tesoreria_dashboard'))

@admin_bp.route('/tesoreria/transferencia', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def transferencia_fondos():
    origen_id = request.form.get('origen_id')
    destino_id = request.form.get('destino_id')
    monto = float(request.form.get('monto'))

    caja_origen = Caja.query.get(origen_id)
    caja_destino = Caja.query.get(destino_id)

    if caja_origen.saldo_actual < monto:
        flash("Fondos insuficientes en origen", "danger")
        return redirect(url_for('admin.tesoreria_dashboard'))

    # 1. Salida de origen
    mov_egreso = MovimientoFinanciero(
        caja_id=origen_id, monto=monto, tipo='EGRESO', 
        motivo=f"Transferencia a {caja_destino.nombre}", es_transferencia=True
    )
    caja_origen.saldo_actual -= monto

    # 2. Entrada a destino
    mov_ingreso = MovimientoFinanciero(
        caja_id=destino_id, monto=monto, tipo='INGRESO', 
        motivo=f"Transferencia desde {caja_origen.nombre}", es_transferencia=True
    )
    caja_destino.saldo_actual += monto

    db.session.add_all([mov_egreso, mov_ingreso])
    db.session.commit()
    flash("Transferencia realizada con éxito", "success")
    return redirect(url_for('admin.tesoreria_dashboard'))




@admin_bp.route('/tesoreria/cerrar-caja/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def cerrar_caja(id):
    caja = Caja.query.get_or_404(id)
    saldo_real = float(request.form.get('saldo_real'))
    obs = request.form.get('observaciones')
    
    saldo_esperado = caja.saldo_actual
    diferencia = saldo_real - saldo_esperado
    
    # 1. Registramos el Cierre
    nuevo_cierre = CierreCaja(
        caja_id=caja.id,
        usuario_id=current_user.id,
        saldo_esperado=saldo_esperado,
        saldo_real=saldo_real,
        diferencia=diferencia,
        observaciones=obs
    )
    db.session.add(nuevo_cierre)
    
    # 2. Ajustamos el saldo de la caja a lo que realmente hay
    # Si faltaba plata, el saldo ahora baja a lo que el vendedor contó.
    caja.saldo_actual = saldo_real 
    
    # 3. Registramos un movimiento automático de ajuste si hubo diferencia
    if diferencia != 0:
        tipo_ajuste = 'INGRESO' if diferencia > 0 else 'EGRESO'
        mov_ajuste = MovimientoFinanciero(
            caja_id=caja.id,
            monto=abs(diferencia),
            tipo=tipo_ajuste,
            motivo=f"AJUSTE POR ARQUEO (Cierre #{caja.id})",
            metodo_detalle='AJUSTE',
            usuario_id=current_user.id
        )
        db.session.add(mov_ajuste)

    db.session.commit()
    
    color = "success" if diferencia == 0 else "warning"
    flash(f"Caja '{caja.nombre}' cerrada. Diferencia registrada: ${diferencia}", color)
    return redirect(url_for('admin.tesoreria_dashboard'))

@admin_bp.route('/tesoreria/historial-cierres')
@login_required
@roles_required('admin', 'superadmin')
def historial_cierres():
    cierres = CierreCaja.query.order_by(CierreCaja.fecha_cierre.desc()).all()
    return render_template('admin/cierres_historial.html', cierres=cierres)



@admin_bp.route('/compras')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def modulo_compras():
    # Necesitamos las sucursales para que el usuario elija dónde entra la mercadería
    proveedores = Proveedor.query.filter_by(activo=True).all()
    productos = Repuesto.query.all()
    sucursales = Sucursal.query.filter_by(activo=True).all() # <--- NUEVO
    
    return render_template('admin/compras.html', 
                           proveedores=proveedores, 
                           productos=productos, 
                           sucursales=sucursales)
    

# --- FUNCIÓN AUXILIAR PARA GENERAR SKU SECUENCIAL ---
def generar_proximo_sku_vacan():
    # Buscamos el último SKU que empiece con "VAC-"
    ultimo = Repuesto.query.filter(Repuesto.sku.like('VAC-%')).order_by(Repuesto.sku.desc()).first()
    
    if not ultimo:
        return "VAC-000001"
    
    try:
        # Extraemos la parte numérica (VAC-000001 -> 000001)
        partes = ultimo.sku.split('-')
        if len(partes) < 2: return "VAC-000001"
        
        numero_actual = int(partes[1])
        nuevo_numero = numero_actual + 1
        # Devolvemos con el formato de 6 ceros
        return f"VAC-{nuevo_numero:06d}"
    except:
        return "VAC-000001"

@admin_bp.route('/compras/procesar', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def procesar_compra():
    # 1. IDENTIFICAR SUCURSAL Y PROVEEDOR DE DESTINO (Mandan sobre todo lo demás)
    if 'archivo_excel' in request.files:
        suc_id_destino = int(request.form.get('sucursal_id'))
        prov_id = request.form.get('proveedor_id')
        nro_fact = request.form.get('nro_factura')
        plazo = int(request.form.get('plazo_pago', 30))
        margen = float(request.form.get('margen_sugerido', 30))
        tipo_comp = request.form.get('tipo_comprobante', 'FACTURA')
        iva_p = float(request.form.get('iva_porcentaje', 21))
        otros_imp = float(request.form.get('impuestos_monto', 0))
    else:
        data = request.get_json()
        suc_id_destino = int(data.get('sucursal_id'))
        prov_id = data.get('proveedor_id')
        nro_fact = data.get('nro_factura')
        plazo = int(data.get('plazo_pago', 30))
        margen = float(data.get('margen_sugerido', 30))
        tipo_comp = data.get('tipo_comprobante', 'FACTURA')
        iva_p = float(data.get('iva_porcentaje', 21))
        otros_imp = float(data.get('impuestos_monto', 0))

    signo_stock = -1 if tipo_comp == 'NC' else 1
    signo_finan = -1 if tipo_comp == 'NC' else 1

    try:
        # 2. INICIALIZAR COMPRA
        nueva_compra = Compra(
            nro_factura=nro_fact, proveedor_id=prov_id, tipo_comprobante=tipo_comp,
            total=0, plazo_pago=plazo, iva_porcentaje=iva_p, 
            impuestos_monto=otros_imp, margen_sugerido=margen
        )
        db.session.add(nueva_compra)
        db.session.flush()

        subtotal_items = 0

        if 'archivo_excel' in request.files:
            # --- LÓGICA EXCEL ---
            archivo = request.files['archivo_excel']
            df = pd.read_excel(archivo)
            df.columns = [c.lower().strip() for c in df.columns]

            for _, row in df.iterrows():
                raw_cod = str(row.get('codigo', '')).strip()
                if not raw_cod or raw_cod.lower() == 'nan':
                    cod = generar_proximo_sku_vacan()
                else:
                    cod = raw_cod.upper()
                    if cod.endswith('.0'): cod = cod[:-2]

                cant = int(row.get('cantidad', 0))
                cost = float(row.get('costo', 0))

                # BUSCAMOS EL SKU ESTRÍCTAMENTE EN LA SUCURSAL DESTINO
                rep = Repuesto.query.filter_by(sku=cod, sucursal_id=suc_id_destino).first()

                if not rep:
                    # Si no existe en esa sucursal, lo creamos nuevo allí
                    rep = Repuesto(
                        sku=cod, nombre=str(row.get('nombre', 'NUEVO')).strip().upper(),
                        stock=0, costo=cost, sucursal_id=suc_id_destino, proveedor_id=prov_id,
                        precio=cost * (1 + (margen / 100))
                    )
                    db.session.add(rep)
                    db.session.flush()

                # Operamos siempre sobre el registro de la sucursal destino
                rep.stock += (cant * signo_stock)
                rep.costo = cost
                rep.precio = cost * (1 + (margen / 100))

                db.session.add(DetalleCompra(
                    compra=nueva_compra, repuesto=rep, nombre_item=rep.nombre,
                    cantidad=cant, costo_unitario=cost
                ))
                subtotal_items += (cant * cost)

        else:
            # --- LÓGICA MANUAL (JSON) ---
            items = data.get('items')
            subtotal_items = float(data.get('subtotal', 0))

            for item in items:
                item_id = str(item['id'])
                costo_item = float(item['costo'])
                cant_item = int(item['cantidad'])
                id_repuesto_final = None

                if item_id.startswith('ADJ_'):
                    pass # Ajuste sin stock
                elif item_id.startswith('NEW_'):
                    # Alta nueva en sucursal destino
                    sku_m = item_id.replace('NEW_', '').upper() or generar_proximo_sku_vacan()
                    rep = Repuesto(
                        sku=sku_m, nombre=item['nombre'].upper(), stock=0, 
                        costo=costo_item, sucursal_id=suc_id_destino, proveedor_id=prov_id,
                        precio=costo_item * (1 + (margen / 100))
                    )
                    db.session.add(rep)
                    db.session.flush()
                    rep.stock += (cant_item * signo_stock)
                    id_repuesto_final = rep.id
                else:
                    # ES UN REPUESTO EXISTENTE (Puede venir de otra sucursal del buscador)
                    rep_seleccionado = Repuesto.query.get(item['id'])
                    if rep_seleccionado:
                        # Buscamos si el MISMO SKU existe en la sucursal donde estamos comprando
                        rep_en_destino = Repuesto.query.filter_by(
                            sku=rep_seleccionado.sku, sucursal_id=suc_id_destino
                        ).first()

                        if not rep_en_destino:
                            # CLONAMOS el repuesto a la sucursal de destino
                            rep_en_destino = Repuesto(
                                sku=rep_seleccionado.sku, sku_vacan=rep_seleccionado.sku_vacan,
                                nombre=rep_seleccionado.nombre, rubro=rep_seleccionado.rubro,
                                subrubro=rep_seleccionado.subrubro, costo=costo_item,
                                precio=costo_item * (1 + (margen / 100)),
                                sucursal_id=suc_id_destino, proveedor_id=prov_id, stock=0
                            )
                            db.session.add(rep_en_destino)
                            db.session.flush()
                        
                        # Sumamos stock en el registro de la sucursal correcta
                        rep_en_destino.stock += (cant_item * signo_stock)
                        rep_en_destino.costo = costo_item
                        rep_en_destino.precio = costo_item * (1 + (margen / 100))
                        id_repuesto_final = rep_en_destino.id

                db.session.add(DetalleCompra(
                    compra=nueva_compra, repuesto_id=id_repuesto_final, 
                    nombre_item=item['nombre'].upper(), cantidad=cant_item, costo_unitario=costo_item
                ))

        # 3. CÁLCULOS FINALES Y CTA CTE
        total_final = (subtotal_items * (1 + (iva_p / 100)) + otros_imp) * signo_finan
        nueva_compra.subtotal = subtotal_items
        nueva_compra.total = total_final

        db.session.add(MovimientoCtaCteProveedor(
            proveedor_id=prov_id, monto=total_final, compra=nueva_compra, 
            sucursal_id=suc_id_destino,
            descripcion=f"{tipo_comp} #{nro_fact} ({'Excel' if 'archivo_excel' in request.files else 'Manual'})"
        ))
        
        db.session.commit()
        
        if 'archivo_excel' in request.files:
            flash(f"Operación exitosa en Sucursal Destino. Total: ${total_final:,.2f}", "success")
            return redirect(url_for('admin.modulo_compras'))
        else:
            return jsonify({"status": "ok", "message": f"Operación exitosa por ${total_final:,.2f}"})

    except Exception as e:
        db.session.rollback()
        if 'archivo_excel' in request.files:
            flash(f"Error: {str(e)}", "danger")
            return redirect(url_for('admin.modulo_compras'))
        else:
            return jsonify({"status": "error", "message": str(e)}), 500
        
        

@admin_bp.route('/proveedores/devolucion-cheque/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def devolver_cheque_cartera(id):
    ch = Cheque.query.get_or_404(id)
    prov_id = ch.proveedor_id 
    gastos = float(request.form.get('gastos') or 0)
    
    # El monto que vuelve a la deuda es el valor del cheque + gastos
    monto_reversion = ch.monto + gastos

    try:
        # 1. ACTUALIZAR CUENTA CORRIENTE DEL PROVEEDOR
        # Ahora que el modelo tiene 'tipo', esta línea ya no dará error
        reversion = MovimientoCtaCteProveedor(
            proveedor_id=prov_id,
            monto=monto_reversion, # Valor positivo SUMA deuda
            tipo='ND',             # Nota de Débito
            descripcion=f"REVERSIÓN PAGO: Devolución Cheque N°{ch.numero} ({ch.banco})"
        )
        db.session.add(reversion)

        # 2. DEVOLVER EL CHEQUE A LA CARTERA
        ch.estado = 'EN_CARTERA'
        ch.proveedor_id = None 
        ch.pago_prov_id = None 
        
        db.session.commit()
        flash(f"Cheque N°{ch.numero} reingresado a cartera. Se restauró la deuda con el proveedor.", "info")
        
    except Exception as e:
        db.session.rollback()
        flash(f"Error al procesar la devolución: {str(e)}", "danger")

    return redirect(url_for('admin.cartera_cheques'))

@admin_bp.route('/cheques/reporte-historico')
@login_required
@roles_required('admin', 'superadmin')
def reporte_historico_cheques():
    # 1. Captura de Filtros (Incluyendo Tipo y Sucursal)
    f_estado = request.args.get('estado')
    f_tipo = request.args.get('tipo')                   # 'FISICO' vs 'ECHEQ'
    f_sucursal = request.args.get('sucursal_id', type=int)
    f_banco = request.args.get('banco')
    f_cliente = request.args.get('cliente_id', type=int)
    f_inicio = request.args.get('inicio')
    f_fin = request.args.get('fin')
    query_busqueda = request.args.get('q', '').strip().lower()

    # Si es admin de sucursal, restringir automáticamente
    if current_user.rol == 'admin':
        f_sucursal = current_user.sucursal_id

    # 2. Consulta Base directa
    query = Cheque.query

    # 3. Aplicación de Filtros
    # A. Filtro por Tipo (Físico vs E-Cheq)
    if f_tipo:
        query = query.filter(Cheque.tipo == f_tipo)

    # B. Filtro por Sucursal (incluye cheques de Venta, de Cta. Cte. y Carga Manual)
    if f_sucursal:
        query = query.outerjoin(Venta, Cheque.venta_id == Venta.id)
        if hasattr(Cheque, 'sucursal_id'):
            condiciones_sucursal = [
                Cheque.sucursal_id == f_sucursal,
                and_(Cheque.sucursal_id.is_(None), Venta.sucursal_id == f_sucursal),
                and_(Cheque.sucursal_id.is_(None), Cheque.venta_id.is_(None))
            ]
        else:
            condiciones_sucursal = [
                Venta.sucursal_id == f_sucursal,
                Cheque.venta_id.is_(None)
            ]
        query = query.filter(or_(*condiciones_sucursal))

    # C. Resto de filtros explícitos sobre Cheque
    if f_estado:
        query = query.filter(Cheque.estado == f_estado)
    if f_banco:
        query = query.filter(Cheque.banco.ilike(f"%{f_banco}%"))
    if f_cliente:
        query = query.filter(Cheque.cliente_id == f_cliente)
    if f_inicio:
        query = query.filter(Cheque.fecha_vencimiento >= datetime.strptime(f_inicio, '%Y-%m-%d').date())
    if f_fin:
        query = query.filter(Cheque.fecha_vencimiento <= datetime.strptime(f_fin, '%Y-%m-%d').date())
    if query_busqueda:
        query = query.filter(
            or_(
                Cheque.numero.ilike(f"%{query_busqueda}%"),
                Cheque.emisor.ilike(f"%{query_busqueda}%")
            )
        )

    cheques = query.order_by(Cheque.fecha_vencimiento.desc()).all()

    # 4. Estadísticas y Desglose de Físicos vs E-Cheqs
    total_monto = sum(float(c.monto or 0) for c in cheques)
    total_echeqs = sum(float(c.monto or 0) for c in cheques if (c.tipo or '').upper() == 'ECHEQ')
    total_fisicos = sum(float(c.monto or 0) for c in cheques if (c.tipo or '').upper() == 'FISICO')

    stats = {
        'total_monto': total_monto,
        'total_echeqs': total_echeqs,
        'total_fisicos': total_fisicos,
        'en_cartera': len([c for c in cheques if c.estado == 'EN_CARTERA']),
        'rechazados': len([c for c in cheques if c.estado == 'RECHAZADO']),
        'entregados': len([c for c in cheques if c.estado == 'ENTREGADO']),
        'depositados': len([c for c in cheques if c.estado in ['DEPOSITADO', 'COBRADO']])
    }

    bancos = db.session.query(Cheque.banco).distinct().all()
    sucursales = Sucursal.query.filter_by(activo=True).all()
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all()

    return render_template('admin/reporte_cheques.html',
                           cheques=cheques,
                           stats=stats,
                           bancos=[b[0] for b in bancos if b[0]],
                           sucursales=sucursales,
                           clientes=clientes,
                           clientes_list=clientes,
                           filtros={
                               'estado': f_estado,
                               'tipo': f_tipo,
                               'sucursal_id': f_sucursal,
                               'banco': f_banco,
                               'cliente_id': f_cliente,
                               'inicio': f_inicio,
                               'fin': f_fin,
                               'q': query_busqueda
                           },
                           hoy=get_argentina_time().date())



@admin_bp.route('/proveedores/ajuste/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def registrar_ajuste_proveedor(id):
    prov = Proveedor.query.get_or_404(id)
    tipo = request.form.get('tipo') # 'NC' o 'ND'
    motivo = request.form.get('motivo')
    monto = float(request.form.get('monto'))
    observaciones = request.form.get('observaciones')
    
    # En Cta Cte Proveedor: ND (+) sube deuda, NC (-) baja deuda
    monto_final = monto if tipo == 'ND' else -monto

    # 1. Crear el movimiento en la cuenta corriente
    nuevo_mov = MovimientoCtaCteProveedor(
        proveedor_id=id,
        monto=monto_final,
        tipo=tipo,
        descripcion=f"{tipo} - {motivo}: {observaciones}"
    )
    db.session.add(nuevo_mov)

    # 2. Lógica Especial: DEVOLUCIÓN DE MERCADERÍA (Solo para NC)
    if motivo == 'Devolución de Mercadería' and tipo == 'NC':
        sku_afectado = request.form.get('sku_devolucion')
        cantidad = int(request.form.get('cantidad_devolucion') or 0)
        if sku_afectado and cantidad > 0:
            # Buscamos el repuesto en la sucursal actual
            rep = Repuesto.query.filter_by(sku=sku_afectado, sucursal_id=current_user.sucursal_id).first()
            if rep:
                rep.stock -= cantidad # Descontamos del stock porque se lo lleva el camión
                flash(f"Se restaron {cantidad} unidades del stock de {rep.nombre}", "info")

    db.session.commit()
    flash(f"Nota de {tipo} registrada exitosamente.", "success")
    return redirect(url_for('admin.detalle_cta_cte_proveedor', id=id))


              
        
@admin_bp.route('/reportes/deudas-proveedores')
@login_required
@roles_required('admin', 'superadmin')
def reporte_deudas_prov():
    filtro = request.args.get('filtro', 'vencidas') # 'vencidas' o 'proximas'
    hoy = get_argentina_time().date()
    
    # Buscamos compras con saldo pendiente (Total > Total Pagado)
    compras_pendientes = Compra.query.filter(Compra.total > Compra.total_pagado).all()
    
    reporte = []
    total_deuda_filtro = 0

    for c in compras_pendientes:
        # Usamos la propiedad 'fecha_vencimiento' que definimos en el modelo
        vencimiento_real = c.fecha_vencimiento
        dias_diferencia = (vencimiento_real - hoy).days
        
        es_vencida = dias_diferencia < 0
        
        # Filtramos según lo que el usuario quiera ver
        if (filtro == 'vencidas' and es_vencida) or (filtro == 'proximas' and not es_vencida):
            reporte.append({
                'compra': c,
                'proveedor': c.proveedor,
                'vencimiento': vencimiento_real,
                'dias_atraso': abs(dias_diferencia) if es_vencida else 0,
                'dias_restantes': dias_diferencia if not es_vencida else 0,
                'saldo': c.saldo_pendiente
            })
            total_deuda_filtro += c.saldo_pendiente

    # Ordenamos por fecha de vencimiento (más viejas primero)
    reporte.sort(key=lambda x: x['vencimiento'])

    return render_template('admin/reporte_deudas_prov.html', 
                           reporte=reporte, 
                           filtro=filtro, 
                           total=total_deuda_filtro,
                           hoy=hoy)        
 
@admin_bp.route('/proveedores/imprimir-pago/<int:movimiento_id>')
@login_required
@roles_required('admin', 'superadmin')
def imprimir_pago_proveedor(movimiento_id):
    # Traemos el pago de la Cta Cte
    mov = MovimientoCtaCteProveedor.query.get_or_404(movimiento_id)
    
    # Gracias a la relación 'detalles_caja' y 'cheques_entregados' en el modelo, 
    # los datos ya viajan dentro del objeto 'mov'.
    
    return render_template('print/orden_pago.html', mov=mov)
# Asegúrate de tener estas funciones e imports en admin.py


def generar_proximo_sku_vacan():
    ultimo = Repuesto.query.filter(Repuesto.sku.like('VAC-%')).order_by(Repuesto.sku.desc()).first()
    if not ultimo:
        return "VAC-000001"
    try:
        partes = ultimo.sku.split('-')
        nuevo_numero = int(partes[1]) + 1
        return f"VAC-{nuevo_numero:06d}"
    except:
        return "VAC-000001"

@admin_bp.route('/inventario/carga-masiva', methods=['GET', 'POST'])
@login_required
@roles_required('admin', 'superadmin')
def carga_masiva_stock():
    if request.method == 'POST':
        archivo = request.files.get('archivo_excel')
        if not archivo:
            flash("No se seleccionó ningún archivo.", "danger")
            return redirect(request.url)

        try:
            # Leemos el Excel con Pandas
            df = pd.read_excel(archivo)
            # Normalizamos nombres de columnas a minúsculas y sin espacios para evitar errores de tipeo
            df.columns = [c.lower().strip() for c in df.columns]
            
            items_procesados = 0
            
            for _, row in df.iterrows():
                # --- 1. LIMPIEZA DE CÓDIGO (SOLUCIÓN AL .0 y NAN) ---
                raw_val = row.get('codigo')
                
                if pd.isna(raw_val) or str(raw_val).strip().lower() == 'nan' or str(raw_val).strip() == "":
                    cod = generar_proximo_sku_vacan() 
                else:
                    # Convertimos a texto y quitamos el .0 si Pandas lo tomó como float
                    cod = str(raw_val).strip()
                    if cod.endswith('.0'):
                        cod = cod[:-2]
                    cod = cod.upper()

                # --- 2. CAPTURA DE CAMPOS SEGÚN TU NUEVO ENCABEZADO ---
                nom = str(row.get('nombre', 'PRODUCTO NUEVO')).strip().upper()
                
                # OEM (Columna 'oem' en el Excel)
                oem = str(row.get('oem', '')).strip().upper() if not pd.isna(row.get('oem')) else None
                
                # Ubicación (Columna 'ubicación almacen' en el Excel)
                ubi = str(row.get('ubicación almacen', '')).strip().upper() if not pd.isna(row.get('ubicación almacen')) else None
                
                s_vacan = str(row.get('sku_vacan', '')).strip().upper() if not pd.isna(row.get('sku_vacan')) else None
                rub = str(row.get('rubro', '')).strip().upper() if not pd.isna(row.get('rubro')) else "GENERAL"
                sub = str(row.get('subrubro', '')).strip().upper() if not pd.isna(row.get('subrubro')) else "GENERAL"
                
                # Sucursal: ID del local (Default: 1)
                suc_id = row.get('sucursal_id')
                suc_id = int(float(suc_id)) if not pd.isna(suc_id) else 1

                # Proveedor: ID del proveedor
                prov_id = row.get('proveedor_id')
                prov_id = int(float(prov_id)) if not pd.isna(prov_id) else None

                # Valores económicos
                cant = int(row.get('stock', 0)) if not pd.isna(row.get('stock')) else 0
                cost = float(row.get('costo', 0)) if not pd.isna(row.get('costo')) else 0.0
                prec = float(row.get('precio', 0)) if not pd.isna(row.get('precio')) else 0.0

                # --- 3. BUSCADOR INTELIGENTE (COINCIDENCIA TRIPLE) ---
                # Buscamos por SKU + SUCURSAL + PROVEEDOR
                rep = Repuesto.query.filter_by(
                    sku=cod, 
                    sucursal_id=suc_id, 
                    proveedor_id=prov_id
                ).first()

                if not rep:
                    # --- 4. AUTO-ALTA (Si no existe esta combinación exacta) ---
                    rep = Repuesto(
                        sku=cod,
                        sku_vacan=s_vacan or generar_proximo_sku_vacan(),
                        codigo_oem=oem,
                        nombre=nom,
                        rubro=rub,
                        subrubro=sub,
                        sucursal_id=suc_id,
                        proveedor_id=prov_id,
                        ubicacion=ubi,
                        stock=cant,
                        costo=cost,
                        precio=prec if prec > 0 else (cost * 1.35)
                    )
                    db.session.add(rep)
                    db.session.flush() 
                    
                    # Registro inicial en historial
                    hist = HistorialPrecio(
                        repuesto=rep, 
                        costo_anterior=0, costo_nuevo=cost,
                        precio_anterior=0, precio_nuevo=rep.precio, 
                        usuario_id=current_user.id
                    )
                    db.session.add(hist)
                else:
                    # --- 5. SUMA AUTOMÁTICA DE STOCK (Misma combinación encontrada) ---
                    if rep.costo != cost or (prec > 0 and rep.precio != prec):
                        hist = HistorialPrecio(
                            repuesto=rep,
                            costo_anterior=rep.costo, costo_nuevo=cost,
                            precio_anterior=rep.precio, precio_nuevo=prec if prec > 0 else rep.precio,
                            usuario_id=current_user.id
                        )
                        db.session.add(hist)
                    
                    # ACTUALIZAMOS DATOS DINÁMICOS
                    rep.stock += cant # SUMAMOS la cantidad nueva
                    rep.costo = cost
                    if prec > 0: rep.precio = prec
                    rep.rubro = rub
                    rep.subrubro = sub
                    rep.codigo_oem = oem # Actualizamos OEM por si cambió
                    rep.ubicacion = ubi   # Actualizamos Ubicación por si cambió
                    if s_vacan: rep.sku_vacan = s_vacan

                items_procesados += 1
                db.session.flush() 

            db.session.commit()
            flash(f"¡Éxito! Se procesaron {items_procesados} artículos. El stock fue sumado para coincidencias de proveedor.", "success")
            return redirect(url_for('inventory.index'))

        except Exception as e:
            db.session.rollback()
            print(f"Error en Carga Masiva: {str(e)}") 
            flash(f"Error al procesar el Excel: {str(e)}", "danger")
            return redirect(url_for('admin.carga_masiva_stock'))

    return render_template('admin/inventario_masivo.html')



# Función auxiliar para convertir HTML a PDF
def render_pdf(template_src, context_dict):
    html = render_template(template_src, **context_dict)
    result = BytesIO()
    pdf = pisa.pisaDocument(BytesIO(html.encode("UTF-8")), result)
    if not pdf.err:
        return result.getvalue()
    return None

@admin_bp.route('/exportar/remito/<int:id>')
@login_required
@roles_required('admin', 'superadmin')
def pdf_remito(id):
    venta = Venta.query.get_or_404(id)
    pdf = render_pdf('print/remito_pdf.html', {'venta': venta})
    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'inline; filename=Remito_Vacan_{id}.pdf'
    return response

@admin_bp.route('/exportar/recibo/<int:mov_id>')
@login_required
@roles_required('admin', 'superadmin')
def pdf_recibo(mov_id):
    mov = MovimientoCtaCte.query.get_or_404(mov_id)
    pdf = render_pdf('print/recibo_pdf.html', {'m': mov})
    response = make_response(pdf)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'inline; filename=Recibo_Vacan_{mov_id}.pdf'
    return response


@admin_bp.route('/traspasos')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def modulo_traspasos():
    sucursales = Sucursal.query.filter_by(activo=True).all()
    # Enviamos los traspasos realizados para el historial
    historial = Traspaso.query.order_by(Traspaso.fecha.desc()).all()
    return render_template('admin/traspasos.html', sucursales=sucursales, historial=historial)




@admin_bp.route('/traspasos/obtener-stock/<int:sucursal_id>')
@login_required
@roles_required('admin', 'superadmin')
def obtener_stock_sucursal(sucursal_id):
    # Capturamos el término de búsqueda que viene del buscador
    query = request.args.get('q', '').strip().lower()
    
    if len(query) < 2:
        return jsonify([]) # No devolvemos nada si la búsqueda es muy corta

    search_term = f"%{query}%"
    
    # Buscamos SOLO en esa sucursal y SOLO lo que coincida con el nombre o SKU
    productos = Repuesto.query.filter_by(sucursal_id=sucursal_id).filter(
        (Repuesto.nombre.ilike(search_term)) | 
        (Repuesto.sku.ilike(search_term))
    ).filter(Repuesto.stock > 0).limit(20).all() # Limitamos a 20 resultados para velocidad total

    return jsonify([{'id': p.id, 'nombre': p.nombre, 'sku': p.sku, 'stock': p.stock} for p in productos])


@admin_bp.route('/traspasos/procesar', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def procesar_traspaso():
    data = request.get_json()
    origen_id = int(data.get('origen_id'))
    destino_id = int(data.get('destino_id'))
    items = data.get('items')

    if origen_id == destino_id:
        return jsonify({"status": "error", "message": "Origen y destino no pueden ser iguales"}), 400

    try:
        nuevo_traspaso = Traspaso(
            sucursal_origen_id=origen_id,
            sucursal_destino_id=destino_id,
            usuario_id=current_user.id,
            observaciones=data.get('observaciones')
        )
        db.session.add(nuevo_traspaso)
        db.session.flush()

        for item in items:
            # 1. Repuesto en Origen
            rep_origen = Repuesto.query.get(item['id'])
            cant = int(item['cantidad'])
            
            if rep_origen.stock < cant:
                raise Exception(f"Stock insuficiente de {rep_origen.nombre} en origen.")

            # 2. Buscar o Crear en Destino (Fusión Inteligente)
            rep_destino = Repuesto.query.filter_by(sku=rep_origen.sku, sucursal_id=destino_id).first()
            
            if not rep_destino:
                # Clonamos el producto en la sucursal de destino si no existía
                rep_destino = Repuesto(
                    sku=rep_origen.sku, sku_vacan=rep_origen.sku_vacan,
                    nombre=rep_origen.nombre, rubro=rep_origen.rubro,
                    subrubro=rep_origen.subrubro, costo=rep_origen.costo,
                    precio=rep_origen.precio, sucursal_id=destino_id,
                    proveedor_id=rep_origen.proveedor_id, stock=0
                )
                db.session.add(rep_destino)
                db.session.flush()

            # 3. Mover las cantidades
            rep_origen.stock -= cant
            rep_destino.stock += cant
            
            # 4. Registrar detalle del traspaso
            detalle = DetalleTraspaso(traspaso_id=nuevo_traspaso.id, repuesto_id=rep_origen.id, cantidad=cant)
            db.session.add(detalle)

        db.session.commit()
        return jsonify({"status": "ok", "traspaso_id": nuevo_traspaso.id})

    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500
    





@admin_bp.route('/reportes/rentabilidad-premium')
@login_required
@roles_required('admin', 'superadmin')
def reporte_rentabilidad():
    # 1. GESTIÓN DE FECHAS (Aseguramos el rango completo del día)
    desde_str = request.args.get('desde', date.today().replace(day=1).strftime('%Y-%m-%d'))
    hasta_str = request.args.get('hasta', date.today().strftime('%Y-%m-%d'))
    f_sucursal = request.args.get('sucursal_id', type=int)
    
    desde = datetime.strptime(desde_str, '%Y-%m-%d')
    hasta = datetime.strptime(hasta_str + " 23:59:59", '%Y-%m-%d %H:%M:%S')
    
    dias_periodo = (hasta - desde).days + 1
    ant_desde = desde - timedelta(days=dias_periodo)
    ant_hasta = desde - timedelta(days=1)

    # 2. LÓGICA DE SUCURSALES (Admin vs Superadmin)
    sucursales_lista = Sucursal.query.filter_by(activo=True).all()

    if current_user.rol == 'admin':
        f_sucursal = current_user.sucursal_id
        sucursales_a_procesar = Sucursal.query.filter_by(id=current_user.sucursal_id).all()
    elif f_sucursal:
        sucursales_a_procesar = Sucursal.query.filter_by(id=f_sucursal).all()
    else:
        sucursales_a_procesar = sucursales_lista
    
    reporte_sucursales = []
    
    # --- TOTALES GLOBALES (INICIALIZACIÓN) ---
    g_stock_costo = 0
    g_stock_venta = 0
    g_ventas_bruto = 0       # <--- Facturación bruta total
    g_devoluciones = 0        # <--- Devoluciones totales
    g_devs_caja = 0           # <--- Devoluciones por caja
    g_devs_cta = 0            # <--- Devoluciones por cta cte
    g_ventas = 0              # <--- Ventas netas totales
    g_compras = 0
    g_cobranzas = 0
    g_gastos = 0
    g_iva_v = 0
    g_iva_c = 0 

    # --- PROCESAMIENTO POR SUCURSAL ---
    for suc in sucursales_a_procesar:
        # A. STOCK VALORIZADO
        s_costo = db.session.query(func.sum(Repuesto.stock * Repuesto.costo)).filter(Repuesto.sucursal_id == suc.id).scalar() or 0
        s_venta = db.session.query(func.sum(Repuesto.stock * Repuesto.precio)).filter(Repuesto.sucursal_id == suc.id).scalar() or 0
        
        # B. VENTAS (Descontando devoluciones de forma precisa)
        ventas_suc_todas = Venta.query.filter(Venta.sucursal_id == suc.id, Venta.fecha.between(desde, hasta)).all()
        s_ventas_bruto = sum(v.total for v in ventas_suc_todas)
        s_v_ids = [v.id for v in ventas_suc_todas]

        # Devoluciones en caja (por venta_id o por caja de la sucursal)
        cajas_suc_ids = [c.id for c in suc.cajas]
        
        q_dev_caja = MovimientoFinanciero.query.filter(
            MovimientoFinanciero.fecha.between(desde, hasta),
            or_(
                MovimientoFinanciero.metodo_detalle == 'DEVOLUCION',
                MovimientoFinanciero.motivo.ilike('%Devolución%')
            )
        )
        if cajas_suc_ids:
            q_dev_caja = q_dev_caja.filter(
                or_(
                    MovimientoFinanciero.caja_id.in_(cajas_suc_ids),
                    MovimientoFinanciero.venta_id.in_(s_v_ids) if s_v_ids else False
                )
            )
        else:
            q_dev_caja = q_dev_caja.filter(MovimientoFinanciero.venta_id.in_(s_v_ids) if s_v_ids else False)
        
        s_dev_caja = sum(m.monto for m in q_dev_caja.all())

        # Devoluciones en Cuenta Corriente
        q_dev_cta = MovimientoCtaCte.query.filter(
            MovimientoCtaCte.sucursal_id == suc.id,
            MovimientoCtaCte.fecha.between(desde, hasta),
            or_(
                MovimientoCtaCte.tipo == 'DEVOLUCION',
                MovimientoCtaCte.descripcion.ilike('%Devolución%')
            )
        )
        s_dev_cta = sum(abs(m.monto) for m in q_dev_cta.all())

        s_devoluciones = s_dev_caja + s_dev_cta
        s_ventas = s_ventas_bruto - s_devoluciones  # <--- Venta neta real

        # IVA de Ventas solo de las Facturadas
        s_iva_v_suc = sum(v.total - (v.total / 1.21) for v in ventas_suc_todas if v.estado_arca == 'FACTURADO')

        # C. COMPRAS (Buscamos en Movimientos de Proveedor)
        s_compras_suc = db.session.query(func.sum(MovimientoCtaCteProveedor.monto)).filter(
            MovimientoCtaCteProveedor.sucursal_id == suc.id,
            MovimientoCtaCteProveedor.monto > 0,
            MovimientoCtaCteProveedor.fecha.between(desde, hasta)
        ).scalar() or 0

        # IVA Compras Real (Crédito Fiscal)
        s_iva_c_suc = db.session.query(func.sum(Compra.subtotal * (Compra.iva_porcentaje / 100)))\
            .join(MovimientoCtaCteProveedor, Compra.id == MovimientoCtaCteProveedor.compra_id)\
            .filter(MovimientoCtaCteProveedor.sucursal_id == suc.id, MovimientoCtaCteProveedor.fecha.between(desde, hasta)).scalar() or 0

        # D. GASTOS Y COBRANZAS (Excluyendo 'DEVOLUCION' para no descontarlo dos veces)
        # Gastos: Cualquier EGRESO en las cajas de esta sucursal que NO sea devolución
        s_gastos_suc = db.session.query(func.sum(MovimientoFinanciero.monto)).filter(
            MovimientoFinanciero.caja_id.in_(cajas_suc_ids) if cajas_suc_ids else False,
            MovimientoFinanciero.tipo == 'EGRESO',
            MovimientoFinanciero.metodo_detalle != 'DEVOLUCION',
            ~MovimientoFinanciero.motivo.ilike('%Devolución%'),
            MovimientoFinanciero.fecha.between(desde, hasta)
        ).scalar() or 0

        # Cobranzas: Cualquier INGRESO que NO sea una venta del POS (Pagos de Cta Cte y Ajustes)
        s_cobranzas_suc = db.session.query(func.sum(MovimientoFinanciero.monto)).filter(
            MovimientoFinanciero.caja_id.in_(cajas_suc_ids) if cajas_suc_ids else False,
            MovimientoFinanciero.tipo == 'INGRESO',
            MovimientoFinanciero.venta_id == None,
            MovimientoFinanciero.fecha.between(desde, hasta)
        ).scalar() or 0

        # Utilidad Estimada (Ventas Netas - Compras Netas - Gastos Netos)
        s_utilidad = (s_ventas / 1.21) - (s_compras_suc / 1.21) - (s_gastos_suc / 1.21)

        reporte_sucursales.append({
            'nombre': suc.nombre,
            'stock_costo': s_costo,
            'ventas_bruto': s_ventas_bruto,
            'devoluciones': s_devoluciones,
            'devs_caja': s_dev_caja,
            'devs_cta': s_dev_cta,
            'ventas': s_ventas,
            'compras': s_compras_suc,
            'gastos': s_gastos_suc,
            'cobranzas': s_cobranzas_suc,
            'utilidad': s_utilidad
        })

        # ACUMULAR TOTALES GLOBALES
        g_stock_costo += s_costo
        g_stock_venta += s_venta
        g_ventas_bruto += s_ventas_bruto
        g_devoluciones += s_devoluciones
        g_devs_caja += s_dev_caja
        g_devs_cta += s_dev_cta
        g_ventas += s_ventas
        g_compras += s_compras_suc
        g_cobranzas += s_cobranzas_suc
        g_gastos += s_gastos_suc
        g_iva_v += s_iva_v_suc
        g_iva_c += s_iva_c_suc

    # --- LÓGICA COMPARATIVA (PERIODO ANTERIOR) ---
    q_ant_v = db.session.query(func.sum(Venta.total)).filter(Venta.fecha.between(ant_desde, ant_hasta))
    if f_sucursal: q_ant_v = q_ant_v.filter_by(sucursal_id=f_sucursal)
    ant_ventas = q_ant_v.scalar() or 0
    
    # Saldos de Cuenta Corriente (Liquidez Actual)
    q_total_cli = db.session.query(func.sum(MovimientoCtaCte.monto))
    q_total_prov = db.session.query(func.sum(MovimientoCtaCteProveedor.monto))
    if f_sucursal:
        q_total_cli = q_total_cli.filter_by(sucursal_id=f_sucursal)
        q_total_prov = q_total_prov.filter_by(sucursal_id=f_sucursal)

    total_cta_cte_clientes = q_total_cli.scalar() or 0
    total_cta_cte_prov = q_total_prov.scalar() or 0

    # Ranking de productos (Top 5)
    q_ranking = db.session.query(Repuesto.nombre, func.sum(DetalleVenta.cantidad).label('total'))\
        .join(DetalleVenta).join(Venta).filter(Venta.fecha.between(desde, hasta))\
        .group_by(Repuesto.id).order_by(text('total DESC'))
    if f_sucursal: q_ranking = q_ranking.filter(Venta.sucursal_id == f_sucursal)
    ranking = q_ranking.limit(5).all()

    # Cheques rechazados totales
    total_rechazados = db.session.query(func.sum(Cheque.monto)).filter_by(estado='RECHAZADO').scalar() or 0

    return render_template('admin/reporte_premium.html',
                           desde=desde_str, hasta=hasta_str,
                           sucursales_data=reporte_sucursales,
                           sucursales_lista=sucursales_lista,
                           f_sucursal=f_sucursal,
                           g_stock_costo=g_stock_costo,
                           g_stock_venta=g_stock_venta,
                           g_ventas_bruto=g_ventas_bruto,
                           g_devoluciones=g_devoluciones,
                           g_devs_caja=g_devs_caja,
                           g_devs_cta=g_devs_cta,
                           g_ventas=g_ventas,
                           g_compras=g_compras,
                           g_cobranzas=g_cobranzas,
                           g_gastos=g_gastos,
                           g_iva_v=g_iva_v,
                           g_iva_c=g_iva_c,
                           total_rechazados=total_rechazados,
                           ranking=ranking,
                           ant_ventas=ant_ventas,
                           ant_compras=0, # Compras periodo anterior (opcional)
                           total_clientes=total_cta_cte_clientes,
                           total_prov=total_cta_cte_prov)
      
    
@admin_bp.route('/auditoria')
@login_required
@roles_required('admin', 'superadmin')
def reporte_auditoria():
    # 1. CAPTURA DE FILTROS
    desde_str = request.args.get('desde', date.today().strftime('%Y-%m-%d'))
    hasta_str = request.args.get('hasta', date.today().strftime('%Y-%m-%d'))
    f_sucursal = request.args.get('sucursal_id', type=int)
    f_usuario = request.args.get('usuario_id', type=int)
    f_tipo = request.args.get('tipo_op') # VENTA, DEVOLUCION, AJUSTE_CTA, COMPRA, CAJA, PRECIO, TRASPASO, CHEQUE, CIERRE

    desde = datetime.strptime(desde_str, '%Y-%m-%d')
    hasta = datetime.strptime(hasta_str + " 23:59:59", '%Y-%m-%d %H:%M:%S')

    if current_user.rol == 'admin':
        f_sucursal = current_user.sucursal_id

    log_auditoria = []

    # --- A. AUDITORÍA DE VENTAS (Protegido contra NoneType en cliente) ---
    if not f_tipo or f_tipo == 'VENTA':
        q_v = Venta.query.options(
            joinedload(Venta.usuario), 
            joinedload(Venta.sucursal), 
            joinedload(Venta.cliente)
        ).filter(Venta.fecha.between(desde, hasta))
        
        if f_sucursal: q_v = q_v.filter(Venta.sucursal_id == f_sucursal)
        if f_usuario: q_v = q_v.filter(Venta.usuario_id == f_usuario)
        
        for v in q_v.all():
            # PROTECCIÓN: Si el cliente no está seteado
            nombre_cliente = v.cliente.razon_social if v.cliente else 'Consumidor Final'
            
            det_v = f"Cliente: {nombre_cliente} | IVA: {v.iva_porcentaje or 0}%"
            if (v.recargo_global or 0) > 0: det_v += f" | Recargo: {v.recargo_global}%"
            if (v.descuento_global or 0) > 0: det_v += f" | Desc: {v.descuento_global}%"
            
            log_auditoria.append({
                'fecha': v.fecha, 
                'usuario': v.usuario.username if v.usuario else 'SISTEMA', 
                'sucursal': v.sucursal.nombre if v.sucursal else 'S/D',
                'tipo': 'VENTA', 
                'referencia': f"Remito #{v.id}", 
                'detalle': det_v, 
                'monto': v.total, 
                'clase': 'success'
            })

    # --- B. AUDITORÍA DE DEVOLUCIONES / REINTEGROS (NUEVO) ---
    if not f_tipo or f_tipo == 'DEVOLUCION':
        # 1. Devoluciones que afectaron Cuenta Corriente
        q_dev_cta = MovimientoCtaCte.query.options(
            joinedload(MovimientoCtaCte.cliente), 
            joinedload(MovimientoCtaCte.sucursal)
        ).filter(
            MovimientoCtaCte.tipo == 'DEVOLUCION',
            MovimientoCtaCte.fecha.between(desde, hasta)
        )
        if f_sucursal: q_dev_cta = q_dev_cta.filter(MovimientoCtaCte.sucursal_id == f_sucursal)
        for dc in q_dev_cta.all():
            nom_c = dc.cliente.razon_social if dc.cliente else 'Consumidor Final'
            log_auditoria.append({
                'fecha': dc.fecha,
                'usuario': 'CAJERO/ADMIN',
                'sucursal': dc.sucursal.nombre if dc.sucursal else 'S/D',
                'tipo': 'DEVOLUCION (CTA)',
                'referencia': f"Venta #{dc.venta_id}" if dc.venta_id else 'REINTEGRO',
                'detalle': f"Crédito a {nom_c}: {dc.descripcion}",
                'monto': abs(dc.monto),
                'clase': 'danger'
            })

        # 2. Devoluciones que salieron en efectivo por caja
        q_dev_caja = MovimientoFinanciero.query.options(
            joinedload(MovimientoFinanciero.caja),
            joinedload(MovimientoFinanciero.usuario)
        ).filter(
            or_(
                MovimientoFinanciero.metodo_detalle == 'DEVOLUCION',
                MovimientoFinanciero.motivo.ilike('%Devolución%')
            ),
            MovimientoFinanciero.fecha.between(desde, hasta)
        )
        if f_sucursal: q_dev_caja = q_dev_caja.join(Caja).filter(Caja.sucursal_id == f_sucursal)
        if f_usuario: q_dev_caja = q_dev_caja.filter(MovimientoFinanciero.usuario_id == f_usuario)
        for dcj in q_dev_caja.all():
            log_auditoria.append({
                'fecha': dcj.fecha,
                'usuario': dcj.usuario.username if dcj.usuario else 'SISTEMA',
                'sucursal': dcj.caja.nombre if dcj.caja else 'CAJA',
                'tipo': 'DEVOLUCION (CAJA)',
                'referencia': f"Venta #{dcj.venta_id}" if dcj.venta_id else 'EFECTIVO',
                'detalle': f"Reintegro físico de fondos: {dcj.motivo}",
                'monto': dcj.monto,
                'clase': 'danger'
            })

    # --- C. AUDITORÍA DE AJUSTES MANUALES (Protegido contra NoneType) ---
    if not f_tipo or f_tipo == 'AJUSTE_CTA':
        # Ajustes en Clientes (Movimientos que NO nacen de una Venta ni son DEVOLUCION)
        q_aj_cli = MovimientoCtaCte.query.options(
            joinedload(MovimientoCtaCte.cliente), 
            joinedload(MovimientoCtaCte.sucursal)
        ).filter(
            MovimientoCtaCte.venta_id == None,
            MovimientoCtaCte.tipo != 'DEVOLUCION',
            MovimientoCtaCte.fecha.between(desde, hasta)
        )
        if f_sucursal: q_aj_cli = q_aj_cli.filter_by(sucursal_id=f_sucursal)
        for m in q_aj_cli.all():
            nom_cli = m.cliente.razon_social if m.cliente else 'Cliente Borrado/SD'
            log_auditoria.append({
                'fecha': m.fecha, 
                'usuario': 'ADMIN',
                'sucursal': m.sucursal.nombre if m.sucursal else 'S/D',
                'tipo': 'AJUSTE CTA (CLI)', 
                'referencia': 'MANUAL', 
                'detalle': f"{nom_cli}: {m.descripcion}", 
                'monto': m.monto, 
                'clase': 'dark'
            })

        # Ajustes en Proveedores (Movimientos que NO nacen de una Compra)
        q_aj_prov = MovimientoCtaCteProveedor.query.options(
            joinedload(MovimientoCtaCteProveedor.proveedor), 
            joinedload(MovimientoCtaCteProveedor.sucursal)
        ).filter(
            MovimientoCtaCteProveedor.compra_id == None, 
            MovimientoCtaCteProveedor.fecha.between(desde, hasta)
        )
        if f_sucursal: q_aj_prov = q_aj_prov.filter_by(sucursal_id=f_sucursal)
        for mp in q_aj_prov.all():
            nom_prov = mp.proveedor.razon_social if mp.proveedor else 'Proveedor Borrado/SD'
            log_auditoria.append({
                'fecha': mp.fecha, 
                'usuario': 'ADMIN',
                'sucursal': mp.sucursal.nombre if mp.sucursal else 'S/D',
                'tipo': 'AJUSTE CTA (PROV)', 
                'referencia': 'MANUAL', 
                'detalle': f"{nom_prov}: {mp.descripcion}", 
                'monto': mp.monto, 
                'clase': 'dark'
            })

    # --- D. AUDITORÍA DE COMPRAS ---
    if not f_tipo or f_tipo == 'COMPRA':
        q_c = Compra.query.options(joinedload(Compra.proveedor)).filter(Compra.fecha.between(desde, hasta))
        if f_sucursal:
            q_c = q_c.join(DetalleCompra).join(Repuesto).filter(Repuesto.sucursal_id == f_sucursal)
        for c in q_c.distinct().all():
            prov_nom = c.proveedor.razon_social if c.proveedor else 'Proveedor Desconocido'
            log_auditoria.append({
                'fecha': c.fecha, 
                'usuario': 'SISTEMA', 
                'sucursal': 'DEPÓSITO',
                'tipo': 'COMPRA', 
                'referencia': f"Fact. #{c.nro_factura}", 
                'detalle': f"Prov: {prov_nom} | Tipo: {c.tipo_comprobante or 'FACTURA'}", 
                'monto': c.total, 
                'clase': 'primary'
            })

    # --- E. AUDITORÍA DE TESORERÍA / CAJA ---
    if not f_tipo or f_tipo == 'CAJA':
        q_m = MovimientoFinanciero.query.options(
            joinedload(MovimientoFinanciero.usuario), 
            joinedload(MovimientoFinanciero.caja)
        ).filter(
            MovimientoFinanciero.fecha.between(desde, hasta),
            MovimientoFinanciero.metodo_detalle != 'DEVOLUCION'  # Ya auditado en DEVOLUCION
        )
        if f_sucursal: 
            q_m = q_m.join(Caja).filter(Caja.sucursal_id == f_sucursal)
        if f_usuario: 
            q_m = q_m.filter(MovimientoFinanciero.usuario_id == f_usuario)
            
        for m in q_m.all():
            nombre_u = m.usuario.username if (hasattr(m, 'usuario') and m.usuario) else 'SISTEMA'
            log_auditoria.append({
                'fecha': m.fecha, 
                'usuario': nombre_u, 
                'sucursal': m.caja.nombre if m.caja else 'S/C', 
                'tipo': m.tipo, 
                'referencia': m.metodo_detalle or 'MANUAL', 
                'detalle': m.motivo, 
                'monto': m.monto, 
                'clase': 'warning' if m.tipo == 'EGRESO' else 'info'
            })

    # --- F. AUDITORÍA DE CAMBIOS DE PRECIOS Y COSTOS ---
    if not f_tipo or f_tipo == 'PRECIO':
        q_p = HistorialPrecio.query.options(
            joinedload(HistorialPrecio.usuario), 
            joinedload(HistorialPrecio.repuesto)
        ).filter(HistorialPrecio.fecha.between(desde, hasta))
        if f_usuario: q_p = q_p.filter(HistorialPrecio.usuario_id == f_usuario)
        for h in q_p.all():
            rep_nombre = h.repuesto.nombre if h.repuesto else 'Repuesto Borrado'
            rep_suc = h.repuesto.sucursal.nombre if (h.repuesto and h.repuesto.sucursal) else 'S/D'
            
            if f_sucursal and h.repuesto and h.repuesto.sucursal_id != f_sucursal:
                continue

            det_precio = f"{rep_nombre} [Precio: ${h.precio_anterior:,.2f} -> ${h.precio_nuevo:,.2f}]"
            if h.costo_anterior != h.costo_nuevo:
                det_precio += f" [Costo: ${h.costo_anterior:,.2f} -> ${h.costo_nuevo:,.2f}]"

            log_auditoria.append({
                'fecha': h.fecha, 
                'usuario': h.usuario.username if h.usuario else 'SISTEMA', 
                'sucursal': rep_suc,
                'tipo': 'PRECIO', 
                'referencia': 'MODIFICACIÓN', 
                'detalle': det_precio, 
                'monto': h.precio_nuevo, 
                'clase': 'secondary'
            })

    # --- G. AUDITORÍA DE TRASPASOS ENTRE SUCURSALES ---
    if not f_tipo or f_tipo == 'TRASPASO':
        q_t = Traspaso.query.options(
            joinedload(Traspaso.usuario),
            joinedload(Traspaso.origen),
            joinedload(Traspaso.destino)
        ).filter(Traspaso.fecha.between(desde, hasta))
        if f_usuario: q_t = q_t.filter(Traspaso.usuario_id == f_usuario)
        for t in q_t.all():
            if f_sucursal and (t.sucursal_origen_id != f_sucursal and t.sucursal_destino_id != f_sucursal):
                continue
            log_auditoria.append({
                'fecha': t.fecha, 
                'usuario': t.usuario.username if t.usuario else 'SISTEMA', 
                'sucursal': t.origen.nombre if t.origen else 'S/D',
                'tipo': 'TRASPASO', 
                'referencia': f"ENVÍO #{t.id}", 
                'detalle': f"Origen: {t.origen.nombre if t.origen else 'S/D'} -> Destino: {t.destino.nombre if t.destino else 'S/D'} ({t.observaciones or 'Sin obs'})", 
                'monto': 0, 
                'clase': 'dark'
            })

    # --- H. AUDITORÍA DE VALORES Y CHEQUES ---
    if not f_tipo or f_tipo == 'CHEQUE':
        # Consulta limpia sin joinedload erróneo
        q_ch = Cheque.query.filter(Cheque.fecha_vencimiento.between(desde.date(), hasta.date()))
        
        for ch in q_ch.all():
            # Si hay filtro de sucursal, verificar vía venta_asociada si existe
            if f_sucursal and hasattr(ch, 'venta_asociada') and ch.venta_asociada:
                if ch.venta_asociada.sucursal_id != f_sucursal:
                    continue

            # Buscar emisor o cliente de forma segura
            cli_ch = ch.emisor or 'Tercero'
            if hasattr(ch, 'cliente_rel') and ch.cliente_rel:
                cli_ch = ch.cliente_rel.razon_social

            tipo_ch = getattr(ch, 'tipo', 'FISICO') or 'FISICO'
            num_ch = getattr(ch, 'numero', 'S/N')
            banco_ch = getattr(ch, 'banco', 'S/B')
            estado_ch = getattr(ch, 'estado', 'EN_CARTERA')

            log_auditoria.append({
                'fecha': datetime.combine(ch.fecha_vencimiento, datetime.min.time()),
                'usuario': 'SISTEMA',
                'sucursal': 'CARTERA',
                'tipo': 'CHEQUE',
                'referencia': f"{tipo_ch} #{num_ch}",
                'detalle': f"Banco: {banco_ch} | Emisor: {cli_ch} | Estado: {estado_ch}",
                'monto': ch.monto,
                'clase': 'danger' if estado_ch == 'RECHAZADO' else ('warning' if estado_ch == 'EN_CARTERA' else 'success')
            })
            
    # --- I. AUDITORÍA DE CIERRES Y ARQUEOS DE CAJA ---
    if not f_tipo or f_tipo == 'CIERRE':
        q_cierres = CierreCaja.query.options(
            joinedload(CierreCaja.caja)
        ).filter(CierreCaja.fecha_cierre.between(desde, hasta))

        if f_usuario: 
            q_cierres = q_cierres.filter(CierreCaja.usuario_id == f_usuario)
        if f_sucursal: 
            q_cierres = q_cierres.join(Caja).filter(Caja.sucursal_id == f_sucursal)

        for cr in q_cierres.all():
            # Obtener nombre del usuario de forma segura mediante su ID
            nombre_cajero = 'CAJERO'
            if cr.usuario_id:
                u = Usuario.query.get(cr.usuario_id)
                if u:
                    nombre_cajero = u.username

            dif_txt = f"+${cr.diferencia:,.2f}" if cr.diferencia > 0 else f"-${abs(cr.diferencia):,.2f}"
            
            log_auditoria.append({
                'fecha': cr.fecha_cierre,
                'usuario': nombre_cajero,
                'sucursal': cr.caja.nombre if cr.caja else 'CAJA',
                'tipo': 'CIERRE CAJA',
                'referencia': f"ARQUEO #{cr.id}",
                'detalle': f"Esperado: ${cr.saldo_esperado:,.2f} | Real: ${cr.saldo_real:,.2f} | Dif: {dif_txt} ({cr.observaciones or 'S/O'})",
                'monto': cr.saldo_real,
                'clase': 'success' if cr.diferencia == 0 else ('danger' if cr.diferencia < 0 else 'warning')
            })
            
            
    # 4. ORDENAMIENTO CRONOLÓGICO DESCENDENTE
    log_auditoria.sort(key=lambda x: x['fecha'], reverse=True)

    usuarios = Usuario.query.filter_by(activo=True).all()
    sucursales = Sucursal.query.filter_by(activo=True).all()

    return render_template('admin/reporte_auditoria.html', 
                           logs=log_auditoria, 
                           usuarios=usuarios, 
                           sucursales=sucursales,
                           desde=desde_str, 
                           hasta=hasta_str, 
                           f_sucursal=f_sucursal, 
                           f_usuario=f_usuario, 
                           f_tipo=f_tipo)
    
    
    
@admin_bp.route('/sistema/backup')
@login_required
@superadmin_required # Solo el dueño total puede descargar la base
def descargar_backup():
    try:
        # 1. Obtenemos la ruta de la base de datos desde la configuración de Flask
        # Esto limpia el prefijo 'sqlite:///' para obtener la ruta del archivo
        db_uri = current_app.config['SQLALCHEMY_DATABASE_URI']
        db_path = db_uri.replace('sqlite:///', '')

        # Si la ruta es relativa, la convertimos en absoluta
        if not os.path.isabs(db_path):
            db_path = os.path.join(current_app.instance_path, db_path)
            # Si no está en instance, probar en la raíz del proyecto
            if not os.path.exists(db_path):
                db_path = os.path.join(current_app.root_path, '..', db_uri.replace('sqlite:///', ''))

        # 2. Verificamos si el archivo existe
        if not os.path.exists(db_path):
            flash(f"Error: No se encontró el archivo de base de datos en {db_path}", "danger")
            return redirect(url_for('admin.dashboard'))

        # 3. Generamos un nombre de archivo con la fecha actual
        fecha_str = datetime.now().strftime("%Y-%m-%d_%H-%M")
        nombre_descarga = f"BACKUP_TOTAL_VACAN_{fecha_str}.db"

        # 4. Enviamos el archivo para descarga
        return send_file(
            db_path,
            as_attachment=True,
            download_name=nombre_descarga,
            mimetype='application/x-sqlite3'
        )

    except Exception as e:
        flash(f"Error al generar el backup: {str(e)}", "danger")
        return redirect(url_for('admin.dashboard'))
    
    
@admin_bp.route('/sistema/api/facturas-pendientes')
@login_required
@roles_required('admin', 'superadmin')
def api_facturas_pendientes_ajuste():
    tipo_entidad = request.args.get('tipo_entidad', '').upper().strip()
    entidad_id = request.args.get('entidad_id', type=int)
    sucursal_id = request.args.get('sucursal_id', type=int)

    if current_user.rol == 'admin':
        sucursal_id = current_user.sucursal_id

    if not entidad_id or tipo_entidad not in ('CLIENTE', 'PROVEEDOR'):
        return jsonify({'facturas': [], 'total_pendiente': 0.0})

    facturas = []
    total_pendiente = 0.0

    if tipo_entidad == 'CLIENTE':
        q = Venta.query.options(joinedload(Venta.sucursal)).filter(
            Venta.cliente_id == entidad_id,
            (Venta.total - func.coalesce(Venta.total_pagado, 0.0)) > 0.01
        )
        if sucursal_id:
            q = q.filter(Venta.sucursal_id == sucursal_id)

        for v in q.order_by(Venta.fecha.asc()).all():
            tipo_c = (getattr(v, 'tipo_comprobante', '') or '').upper()
            estado_v = (getattr(v, 'estado', '') or '').upper()
            if tipo_c in ('PRESUPUESTO', 'NC', 'NOTA DE CREDITO', 'NOTA_CREDITO') or estado_v in ('ANULADA', 'CANCELADA'):
                continue

            tot = round(float(v.total or 0.0), 2)
            pag = round(float(v.total_pagado or 0.0), 2)
            saldo = round(tot - pag, 2)
            if saldo <= 0.01:
                continue

            facturas.append({
                'id': v.id,
                'comprobante': f"{tipo_c or 'REMITO'} #{v.id}",
                'fecha': v.fecha.strftime('%d/%m/%Y') if v.fecha else 'S/F',
                'sucursal': v.sucursal.nombre if getattr(v, 'sucursal', None) else 'S/D',
                'total': tot,
                'pagado': pag,
                'saldo': saldo
            })
            total_pendiente += saldo

    else:  # PROVEEDOR
        q = Compra.query.options(
            joinedload(Compra.movimiento_cta).joinedload(MovimientoCtaCteProveedor.sucursal)
        ).filter(
            Compra.proveedor_id == entidad_id,
            (Compra.total - func.coalesce(Compra.total_pagado, 0.0)) > 0.01
        )
        if sucursal_id:
            q = q.join(MovimientoCtaCteProveedor).filter(MovimientoCtaCteProveedor.sucursal_id == sucursal_id)

        for c in q.order_by(Compra.fecha.asc()).all():
            tipo_c = (getattr(c, 'tipo_comprobante', '') or '').upper()
            if tipo_c in ('NC', 'NOTA DE CREDITO', 'NOTA_CREDITO'):
                continue

            tot = round(float(c.total or 0.0), 2)
            pag = round(float(c.total_pagado or 0.0), 2)
            saldo = round(tot - pag, 2)
            if saldo <= 0.01:
                continue

            suc_nombre = 'S/D'
            if getattr(c, 'movimiento_cta', None) and getattr(c.movimiento_cta, 'sucursal', None):
                suc_nombre = c.movimiento_cta.sucursal.nombre

            facturas.append({
                'id': c.id,
                'comprobante': f"{tipo_c or 'FACTURA'} #{c.nro_factura or c.id}",
                'fecha': c.fecha.strftime('%d/%m/%Y') if c.fecha else 'S/F',
                'sucursal': suc_nombre,
                'total': tot,
                'pagado': pag,
                'saldo': saldo
            })
            total_pendiente += saldo

    return jsonify({
        'facturas': facturas,
        'total_pendiente': round(total_pendiente, 2)
    })


@admin_bp.route('/sistema/gestion-saldos-manual', methods=['GET', 'POST'])
@login_required
@roles_required('admin', 'superadmin')
def gestion_saldos_manual():
    import json

    if request.method == 'POST':
        tipo_entidad = request.form.get('tipo_entidad', '').upper().strip()  # CLIENTE / PROVEEDOR
        entidad_id = request.form.get('entidad_id', type=int)
        sucursal_id = request.form.get('sucursal_id', type=int)
        sentido = request.form.get('sentido', 'DESCONTAR').upper().strip()   # DESCONTAR (-) | SUMAR (+)
        monto_ingresado = abs(float(request.form.get('monto') or 0))
        motivo = (request.form.get('motivo') or 'AJUSTE').strip().upper()
        obs = (request.form.get('observaciones') or '').strip().upper()
        imputaciones_raw = request.form.get('imputaciones_json', '[]')

        if current_user.rol == 'admin':
            sucursal_id = current_user.sucursal_id

        try:
            imputaciones = json.loads(imputaciones_raw) if imputaciones_raw else []
        except Exception:
            imputaciones = []

        descripcion_base = f"{motivo}: {obs}" if obs else motivo

        try:
            if not entidad_id or tipo_entidad not in ('CLIENTE', 'PROVEEDOR'):
                raise ValueError("Debe seleccionar un Cliente o Proveedor válido.")

            # --- CASO A: SUMAR DEUDA / SALDO INICIAL (+) ---
            if sentido == 'SUMAR':
                if monto_ingresado <= 0:
                    raise ValueError("El monto del ajuste debe ser mayor a $0.")

                if tipo_entidad == 'CLIENTE':
                    nuevo_mov = MovimientoCtaCte(
                        cliente_id=entidad_id,
                        sucursal_id=sucursal_id,
                        monto=round(monto_ingresado, 2),
                        tipo='DEUDA',
                        descripcion=descripcion_base
                    )
                    db.session.add(nuevo_mov)
                else:
                    nuevo_mov_p = MovimientoCtaCteProveedor(
                        proveedor_id=entidad_id,
                        sucursal_id=sucursal_id,
                        monto=round(monto_ingresado, 2),
                        tipo='COMPRA',
                        descripcion=descripcion_base
                    )
                    db.session.add(nuevo_mov_p)

                db.session.commit()
                flash(f"Cargo / saldo positivo de ${monto_ingresado:,.2f} registrado con éxito.", "success")
                return redirect(url_for('admin.gestion_saldos_manual'))

            # --- CASO B: DESCONTAR / CANCELAR FACTURAS PENDIENTES (-) ---
            total_imputado = 0.0
            detalle_facturas = []

            if tipo_entidad == 'CLIENTE':
                for imp in imputaciones:
                    vid = int(imp.get('id') or 0)
                    monto_imp = round(float(imp.get('monto') or 0), 2)
                    if vid <= 0 or monto_imp <= 0:
                        continue

                    venta_obj = Venta.query.get(vid)
                    if not venta_obj or venta_obj.cliente_id != entidad_id:
                        continue

                    saldo_real = round(float(venta_obj.total or 0.0) - float(venta_obj.total_pagado or 0.0), 2)
                    if saldo_real <= 0.01:
                        continue

                    aplicar = round(min(monto_imp, saldo_real), 2)
                    venta_obj.total_pagado = round(float(venta_obj.total_pagado or 0.0) + aplicar, 2)
                    saldo_nuevo = round(float(venta_obj.total or 0.0) - venta_obj.total_pagado, 2)

                    if hasattr(venta_obj, 'esta_pagada'):
                        venta_obj.esta_pagada = (saldo_nuevo <= 0.01)
                    if hasattr(venta_obj, 'estado'):
                        venta_obj.estado = 'PAGADA' if saldo_nuevo <= 0.01 else 'PARCIAL'

                    estado_txt = 'TOTAL' if saldo_nuevo <= 0.01 else f'PARCIAL (Resta ${saldo_nuevo:,.2f})'
                    detalle_facturas.append(f"Remito #{venta_obj.id} ${aplicar:,.2f} [{estado_txt}]")
                    total_imputado += aplicar

                    # Movimiento ligado a la factura descontada
                    db.session.add(MovimientoCtaCte(
                        cliente_id=entidad_id,
                        venta_id=venta_obj.id,
                        sucursal_id=venta_obj.sucursal_id or sucursal_id,
                        monto=-aplicar,
                        tipo='PAGO',
                        descripcion=f"{descripcion_base} | Aplicado a Remito #{venta_obj.id} ({estado_txt})"
                    ))

                # Si quedó excedente sin factura o no seleccionó ninguna factura, se carga a cuenta general
                restante_sin_imputar = round(max(monto_ingresado - total_imputado, 0.0), 2)
                if restante_sin_imputar > 0.01:
                    db.session.add(MovimientoCtaCte(
                        cliente_id=entidad_id,
                        sucursal_id=sucursal_id,
                        monto=-restante_sin_imputar,
                        tipo='PAGO',
                        descripcion=f"{descripcion_base} | Ajuste a cuenta"
                    ))

                total_final = round(total_imputado + restante_sin_imputar, 2)
                if total_final <= 0:
                    raise ValueError("Debe seleccionar al menos una factura o ingresar un monto mayor a $0.")

            else:  # PROVEEDOR
                for imp in imputaciones:
                    cid = int(imp.get('id') or 0)
                    monto_imp = round(float(imp.get('monto') or 0), 2)
                    if cid <= 0 or monto_imp <= 0:
                        continue

                    compra_obj = Compra.query.get(cid)
                    if not compra_obj or compra_obj.proveedor_id != entidad_id:
                        continue

                    saldo_real = round(float(compra_obj.total or 0.0) - float(compra_obj.total_pagado or 0.0), 2)
                    if saldo_real <= 0.01:
                        continue

                    aplicar = round(min(monto_imp, saldo_real), 2)
                    compra_obj.total_pagado = round(float(compra_obj.total_pagado or 0.0) + aplicar, 2)
                    saldo_nuevo = round(float(compra_obj.total or 0.0) - compra_obj.total_pagado, 2)

                    if hasattr(compra_obj, 'esta_pagada'):
                        compra_obj.esta_pagada = (saldo_nuevo <= 0.01)

                    estado_txt = 'TOTAL' if saldo_nuevo <= 0.01 else f'PARCIAL (Resta ${saldo_nuevo:,.2f})'
                    nro_comp = compra_obj.nro_factura or f"#{compra_obj.id}"
                    detalle_facturas.append(f"Fact. {nro_comp} ${aplicar:,.2f} [{estado_txt}]")
                    total_imputado += aplicar

                total_final = round(max(monto_ingresado, total_imputado), 2)
                if total_final <= 0:
                    raise ValueError("Debe seleccionar al menos una factura o ingresar un monto mayor a $0.")

                desc_prov = descripcion_base
                if detalle_facturas:
                    desc_prov += " | Aplicado a: " + ", ".join(detalle_facturas)

                db.session.add(MovimientoCtaCteProveedor(
                    proveedor_id=entidad_id,
                    sucursal_id=sucursal_id,
                    monto=-total_final,
                    tipo='PAGO',
                    descripcion=desc_prov
                ))

            db.session.commit()
            resumen_msg = f"Ajuste de -${total_final:,.2f} registrado con éxito."
            if detalle_facturas:
                resumen_msg += " Imputado: " + " | ".join(detalle_facturas)
            flash(resumen_msg, "success")

        except Exception as e:
            db.session.rollback()
            flash(f"Error al procesar: {str(e)}", "danger")

        return redirect(url_for('admin.gestion_saldos_manual'))

    # Datos para la vista
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all()
    proveedores = Proveedor.query.filter_by(activo=True).order_by(Proveedor.razon_social).all()
    sucursales = Sucursal.query.filter_by(activo=True).all()
    if current_user.rol == 'admin':
        sucursales = [s for s in sucursales if s.id == current_user.sucursal_id]

    return render_template('admin/gestion_saldos.html',
                           clientes=clientes,
                           proveedores=proveedores,
                           sucursales=sucursales)
    
    

@admin_bp.route('/cheque/nuevo-manual', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def cargar_cheque_manual():
    try:
        monto = float(request.form.get('monto'))
        caja_id = request.form.get('caja_id')

        caja = obtener_caja_autorizada(caja_id, solo_activas=True)
        if not caja:
            flash("Error: La caja seleccionada está inactiva o no pertenece a su sucursal.", "danger")
            return redirect(url_for('admin.cartera_cheques'))

        ch_kwargs = {
            'banco': (request.form.get('banco') or '').upper(),
            'numero': request.form.get('numero'),
            'emisor': (request.form.get('emisor') or '').upper(),
            'monto': monto,
            'fecha_vencimiento': datetime.strptime(request.form.get('vencimiento'), '%Y-%m-%d').date(),
            'tipo': request.form.get('tipo'),
            'cliente_id': request.form.get('cliente_id') or None,
            'estado': 'EN_CARTERA'
        }
        if hasattr(Cheque, 'caja_id'):
            ch_kwargs['caja_id'] = caja.id
        if hasattr(Cheque, 'sucursal_id'):
            ch_kwargs['sucursal_id'] = current_user.sucursal_id or caja.sucursal_id

        nuevo_ch = Cheque(**ch_kwargs)
        db.session.add(nuevo_ch)

        caja.saldo_actual += monto
        mov_f = MovimientoFinanciero(
            caja_id=caja.id,
            monto=monto,
            tipo='INGRESO',
            motivo=f"CARGA INICIAL: Cheque {nuevo_ch.banco} N°{nuevo_ch.numero}",
            metodo_detalle='CHEQUE',
            usuario_id=current_user.id
        )
        db.session.add(mov_f)

        db.session.commit()
        flash("Cheque cargado correctamente en cartera.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al cargar cheque: {str(e)}", "danger")

    return redirect(url_for('admin.cartera_cheques'))



@admin_bp.route('/api/cliente/rapido', methods=['POST'])
@login_required
def cliente_nuevo_pos():
    data = request.get_json() or {}
    razon_social = (data.get('razon_social') or '').strip().upper()
    cuit = (data.get('cuit') or '').strip()
    condicion_iva = (data.get('condicion_iva') or 'Consumidor Final').strip()

    condiciones_validas = [
        "Responsable Inscripto",
        "Monotributista",
        "Exento",
        "Consumidor Final",
        "No Responsable"
    ]
    if condicion_iva not in condiciones_validas:
        condicion_iva = "Consumidor Final"

    if not razon_social or not cuit:
        return jsonify({"status": "error", "message": "Nombre y CUIT son obligatorios"}), 400

    existente = Cliente.query.filter_by(cuit=cuit).first()
    if existente:
        return jsonify({"status": "error", "message": f"El CUIT ya existe: {existente.razon_social}"}), 400

    try:
        nuevo = Cliente(
            razon_social=razon_social,
            cuit=cuit,
            condicion_iva=condicion_iva,
            activo=True
        )
        db.session.add(nuevo)
        db.session.commit()
        return jsonify({
            "status": "ok", 
            "id": nuevo.id, 
            "razon_social": nuevo.razon_social, 
            "cuit": nuevo.cuit,
            "condicion_iva": nuevo.condicion_iva
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500
    
    
    
@admin_bp.route('/tesoreria/editar/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin')
def editar_caja(id):
    caja = Caja.query.get_or_404(id)
    rol = (getattr(current_user, 'rol', '') or '').strip().lower()

    if rol != 'superadmin':
        if not current_user.sucursal_id or caja.sucursal_id != current_user.sucursal_id:
            flash("Acceso denegado: No tiene permisos para editar esta cuenta.", "danger")
            return redirect(url_for('admin.tesoreria_dashboard'))

    caja.nombre = request.form.get('nombre').strip().upper()
    caja.tipo = request.form.get('tipo')

    # Si el modal de edición envía el switch/select de estado
    if 'tiene_switch_activo' in request.form or 'activo' in request.form:
        nuevo_estado = bool(request.form.get('activo')) and str(request.form.get('activo')).lower() not in ('0', 'false', 'off')
        saldo_actual = round(float(caja.saldo_actual or 0.0), 2)
        if not nuevo_estado and abs(saldo_actual) > 0.01:
            flash(
                f"No se puede inactivar '{caja.nombre}' porque tiene un saldo de ${saldo_actual:,.2f}.",
                "warning"
            )
            return redirect(url_for('admin.tesoreria_dashboard'))
        caja.activo = nuevo_estado

    # Cambio de Sucursal (Solo permitido para Superadmin)
    if rol == 'superadmin' and 'sucursal_id' in request.form:
        sid = (request.form.get('sucursal_id') or '').strip()
        caja.sucursal_id = int(sid) if (sid.isdigit() and int(sid) > 0) else None

    try:
        db.session.commit()
        flash(f"La cuenta '{caja.nombre}' fue actualizada correctamente.", "success")
    except Exception as e:
        db.session.rollback()
        flash(f"Error al actualizar: {str(e)}", "danger")

    return redirect(url_for('admin.tesoreria_dashboard'))



@admin_bp.route('/api/buscar-clientes-pos')
@login_required
def buscar_clientes_pos():
    query = request.args.get('q', '').strip().lower()
    
    if len(query) < 2:
        return jsonify([])

    search_term = f"%{query}%"
    
    # Buscamos por Razón Social (Nombre/Apellido) o por CUIT/DNI
    # Limitamos a 10 para que sea instantáneo
    clientes = Cliente.query.filter(
        (Cliente.razon_social.ilike(search_term)) | 
        (Cliente.cuit.ilike(search_term))
    ).filter(Cliente.activo == True).limit(10).all()

    return jsonify([{
        'id': c.id,
        'razon_social': c.razon_social,
        'cuit': c.cuit
    } for c in clientes])
    
    

@admin_bp.route('/reporte-operaciones-detallado')
@login_required
@roles_required('admin', 'superadmin')
def reporte_operaciones_detallado():
    # 1. CAPTURA DE FILTROS
    desde = request.args.get('desde')
    hasta = request.args.get('hasta')
    sucursal_id = request.args.get('sucursal_id', type=int)
    caja_id = request.args.get('caja_id', type=int)
    cliente_id = request.args.get('cliente_id', type=int)
    motivos_sel = [m.strip() for m in request.args.getlist('motivos') if m and m.strip()]
    rubros_sel = [r.strip() for r in request.args.getlist('rubros_flujo') if r and r.strip()]

    # 2. GESTIÓN DE FECHAS
    if desde and hasta:
        f_inicio = datetime.strptime(desde, '%Y-%m-%d')
        f_fin = datetime.strptime(hasta + " 23:59:59", '%Y-%m-%d %H:%M:%S')
    else:
        # Por defecto, últimos 30 días
        f_fin = get_argentina_time()
        f_inicio = f_fin - timedelta(days=30)

    # --- 3. CONSULTA DE VENTAS (FACTURACIÓN) ---
    query_v = Venta.query.options(
        joinedload(Venta.cliente),
        joinedload(Venta.detalles).joinedload(DetalleVenta.repuesto),
        joinedload(Venta.movimientos_fina).joinedload(MovimientoFinanciero.caja)
    ).filter(Venta.fecha.between(f_inicio, f_fin))

    if sucursal_id:
        query_v = query_v.filter(Venta.sucursal_id == sucursal_id)
    if cliente_id:
        query_v = query_v.filter(Venta.cliente_id == cliente_id)

    ventas = query_v.order_by(Venta.fecha.desc()).all()

    # --- 4. CONSULTA DE COMPRAS (FACTURACIÓN PROVEEDORES) ---
    query_c = Compra.query.options(
        joinedload(Compra.proveedor),
        joinedload(Compra.detalles).joinedload(DetalleCompra.repuesto),
        joinedload(Compra.movimiento_cta).joinedload(MovimientoCtaCteProveedor.detalles_pago).joinedload(MovimientoFinanciero.caja)
    ).filter(Compra.fecha.between(f_inicio, f_fin))

    if sucursal_id:
        query_c = query_c.join(MovimientoCtaCteProveedor).filter(MovimientoCtaCteProveedor.sucursal_id == sucursal_id)

    compras = query_c.order_by(Compra.fecha.desc()).all()

    # --- 5. CONSULTA DE TESORERÍA (COBRANZAS Y PAGOS EXTERNOS) ---
    # REGLA: es_transferencia == False para no duplicar por movimientos internos
    query_movs_base = MovimientoFinanciero.query.join(Caja).options(
        joinedload(MovimientoFinanciero.caja)
    ).filter(
        MovimientoFinanciero.fecha.between(f_inicio, f_fin),
        MovimientoFinanciero.es_transferencia == False
    )

    if sucursal_id:
        # Filtro estricto: Solo movimientos de cajas que pertenezcan a esa sucursal
        query_movs_base = query_movs_base.filter(Caja.sucursal_id == sucursal_id)

    if caja_id:
        query_movs_base = query_movs_base.filter(MovimientoFinanciero.caja_id == caja_id)

    # Catálogo de Subrubros / Categorías de Caja y Tesorería
    categorias_tesoreria = CategoriaMovimiento.query.order_by(CategoriaMovimiento.nombre.asc()).all()
    categorias_map = {cat.id: cat.nombre for cat in categorias_tesoreria}

    # Etiquetas legibles para los tipos comerciales / operativos
    tipos_flujo_meta = {
        'TIPO:COBROS_CLIENTES': 'Cobros a Clientes (Cta. Cte.)',
        'TIPO:COBROS_VENTAS_POS': 'Cobros de Ventas POS',
        'TIPO:PAGOS_PROVEEDORES': 'Pagos a Proveedores',
        'TIPO:DEVOLUCIONES': 'Devoluciones / Reintegros',
        'TIPO:CHEQUES_ARQUEOS': 'Cheques y Ajustes de Arqueo',
        'CAT:SIN_CATEGORIA': 'Manuales sin Subrubro',
    }

    # Construcción de condiciones para el filtro múltiple de Subrubros + Cobros/Pagos
    query_movs = query_movs_base
    if rubros_sel:
        condiciones_rubro = []
        cat_ids_sel = []

        for val in rubros_sel:
            if val == 'TIPO:COBROS_CLIENTES':
                condiciones_rubro.append(and_(
                    MovimientoFinanciero.tipo == 'INGRESO',
                    MovimientoFinanciero.motivo.ilike('%Cobranza%')
                ))
            elif val == 'TIPO:COBROS_VENTAS_POS':
                condiciones_rubro.append(and_(
                    MovimientoFinanciero.tipo == 'INGRESO',
                    or_(
                        MovimientoFinanciero.venta_id.isnot(None),
                        MovimientoFinanciero.motivo.ilike('Venta %')
                    )
                ))
            elif val == 'TIPO:PAGOS_PROVEEDORES':
                conds_prov = [
                    MovimientoFinanciero.motivo.ilike('Pago a Prov%'),
                    MovimientoFinanciero.motivo.ilike('Pago a Proveedor:%'),
                    MovimientoFinanciero.motivo.ilike('Endoso Cheque%')
                ]
                if hasattr(MovimientoFinanciero, 'pago_prov_id'):
                    conds_prov.append(MovimientoFinanciero.pago_prov_id.isnot(None))
                condiciones_rubro.append(and_(
                    MovimientoFinanciero.tipo == 'EGRESO',
                    or_(*conds_prov)
                ))
            elif val == 'TIPO:DEVOLUCIONES':
                condiciones_rubro.append(or_(
                    MovimientoFinanciero.metodo_detalle == 'DEVOLUCION',
                    MovimientoFinanciero.motivo.ilike('%Devoluci%')
                ))
            elif val == 'TIPO:CHEQUES_ARQUEOS':
                condiciones_rubro.append(or_(
                    MovimientoFinanciero.metodo_detalle == 'AJUSTE',
                    MovimientoFinanciero.motivo.ilike('AJUSTE POR ARQUEO%'),
                    MovimientoFinanciero.motivo.ilike('DEPOSITO: Cheque%'),
                    MovimientoFinanciero.motivo.ilike('COBRO_EFECTIVO: Cheque%'),
                    MovimientoFinanciero.motivo.ilike('RECHAZO: Cheque%'),
                    MovimientoFinanciero.motivo.ilike('CARGA INICIAL: Cheque%')
                ))
            elif val == 'CAT:SIN_CATEGORIA':
                condiciones_rubro.append(and_(
                    MovimientoFinanciero.metodo_detalle == 'MANUAL',
                    MovimientoFinanciero.categoria_id.is_(None)
                ))
            elif val.startswith('CAT:'):
                try:
                    cat_ids_sel.append(int(val.split(':', 1)[1]))
                except ValueError:
                    pass

        if cat_ids_sel:
            condiciones_rubro.append(MovimientoFinanciero.categoria_id.in_(cat_ids_sel))

        if condiciones_rubro:
            query_movs = query_movs.filter(or_(*condiciones_rubro))

    # Lista de motivos disponibles (respeta fechas, sucursal, caja y subrubro seleccionado)
    motivos_raw = (
        query_movs.with_entities(MovimientoFinanciero.motivo)
        .filter(MovimientoFinanciero.motivo.isnot(None), MovimientoFinanciero.motivo != '')
        .distinct()
        .order_by(MovimientoFinanciero.motivo.asc())
        .all()
    )
    motivos_disponibles = sorted(
        {row[0].strip() for row in motivos_raw if row[0] and row[0].strip()} | set(motivos_sel),
        key=lambda x: x.lower()
    )

    # Aplicar filtro múltiple de motivos (1 o varios seleccionados)
    if motivos_sel:
        query_movs = query_movs.filter(func.trim(MovimientoFinanciero.motivo).in_(motivos_sel))

    movimientos_todos = query_movs.order_by(MovimientoFinanciero.fecha.desc()).all()

    # Etiquetas legibles para los chips seleccionados de rubros_flujo
    rubros_labels_map = dict(tipos_flujo_meta)
    for cat in categorias_tesoreria:
        rubros_labels_map[f"CAT:{cat.id}"] = cat.nombre

    # --- 6. PROCESAMIENTO DE TOTALES PARA EL RESUMEN (CON DEVOLUCIONES) ---
    cobros_detalle = {}
    pagos_detalle = {}
    total_cobrado = 0
    total_pagado = 0
    total_devoluciones = 0

    for m in movimientos_todos:
        nombre_caja = m.caja.nombre
        tipo_caja = m.caja.tipo or 'FISICA'

        # Identificar si es una devolución de dinero por caja
        if m.metodo_detalle == 'DEVOLUCION':
            total_devoluciones += m.monto

        if m.tipo == 'INGRESO':
            if nombre_caja not in cobros_detalle:
                cobros_detalle[nombre_caja] = {'monto': 0, 'tipo': tipo_caja}
            cobros_detalle[nombre_caja]['monto'] += m.monto
            total_cobrado += m.monto
        else:
            if nombre_caja not in pagos_detalle:
                pagos_detalle[nombre_caja] = {'monto': 0, 'tipo': tipo_caja}
            pagos_detalle[nombre_caja]['monto'] += m.monto
            total_pagado += m.monto

    ventas_total_bruto = sum(v.total for v in ventas)

    resumen = {
        'ventas_total': ventas_total_bruto,
        'devoluciones_total': total_devoluciones,
        'ventas_netas': ventas_total_bruto - total_devoluciones,
        'compras_total': sum(c.total for c in compras),
        'total_cobrado': total_cobrado,
        'total_pagado': total_pagado,
        'cobros_detalle': cobros_detalle,
        'pagos_detalle': pagos_detalle,
        'balance_caja': total_cobrado - total_pagado
    }

    # 7. DATOS PARA FILTROS
    sucursales = Sucursal.query.filter_by(activo=True).all()
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all()

    # Selector de cajas dinámico según sucursal
    if sucursal_id:
        cajas_dropdown = Caja.query.filter_by(sucursal_id=sucursal_id).all()
    elif current_user.rol == 'admin':
        cajas_dropdown = Caja.query.filter(or_(Caja.sucursal_id == current_user.sucursal_id, Caja.tipo == 'VIRTUAL')).all()
    else:
        cajas_dropdown = Caja.query.all()

    # 8. RETORNO A LA VISTA
    cobranzas_lista = [m for m in movimientos_todos if m.tipo == 'INGRESO']
    pagos_lista = [m for m in movimientos_todos if m.tipo == 'EGRESO']

    return render_template('admin/reporte_operaciones_detallado.html',
                           ventas=ventas,
                           compras=compras,
                           cobranzas=cobranzas_lista,
                           pagos=pagos_lista,
                           movimientos=movimientos_todos,
                           resumen=resumen,
                           sucursales=sucursales,
                           clientes=clientes,
                           cajas=cajas_dropdown,
                           motivos_disponibles=motivos_disponibles,
                           motivos_sel=motivos_sel,
                           categorias_tesoreria=categorias_tesoreria,
                           categorias_map=categorias_map,
                           rubros_sel=rubros_sel,
                           rubros_labels_map=rubros_labels_map,
                           filtros={
                               'desde': desde or '',
                               'hasta': hasta or '',
                               'sucursal_id': sucursal_id,
                               'caja_id': caja_id,
                               'cliente_id': cliente_id,
                               'motivos': motivos_sel,
                               'rubros_flujo': rubros_sel
                           })
    
    
@admin_bp.route('/devoluciones')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def modulo_devoluciones():
    q = request.args.get('q', '').strip()
    ventas = []
    if q:
        # Buscamos la venta cargando sus detalles para tener los precios históricos
        ventas = Venta.query.options(joinedload(Venta.detalles)).join(Cliente).filter(
            or_(Venta.id == q, Cliente.razon_social.ilike(f"%{q}%"))
        ).order_by(Venta.id.desc()).limit(10).all()
    
    # Filtramos cajas según la sucursal del usuario
    cajas = Caja.query.filter(or_(Caja.sucursal_id == current_user.sucursal_id, Caja.tipo == 'VIRTUAL')).all()
    
    return render_template('admin/devoluciones.html', ventas=ventas, cajas=cajas, busqueda=q)

@admin_bp.route('/devoluciones/procesar', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def procesar_devolucion():
    data = request.get_json() or {}
    venta_id = data.get('venta_id')
    items_a_devolver = data.get('items', [])
    metodo = data.get('metodo')
    caja_id = data.get('caja_id')

    venta = Venta.query.get_or_404(venta_id)
    total_reintegro = 0.0

    try:
        for item in items_a_devolver:
            detalle = DetalleVenta.query.get(item.get('detalle_id'))
            if not detalle:
                continue

            cant_dev = int(item.get('cantidad') or 0)
            dto_porcentaje = float(item.get('descuento', 0) or 0)

            if cant_dev <= 0:
                continue

            # 1. RE-INGRESAR STOCK
            if detalle.repuesto_id:
                rep = Repuesto.query.get(detalle.repuesto_id)
                if rep:
                    rep.stock += cant_dev

            # 2. CALCULAR MONTO CON DESCUENTO
            precio_original = float(detalle.precio_unitario or 0.0)
            precio_devolucion = precio_original * (1 - (dto_porcentaje / 100.0))
            monto_item = precio_devolucion * cant_dev
            total_reintegro += monto_item

        total_reintegro = round(total_reintegro, 2)

        # 3. GESTIÓN FINANCIERA
        if total_reintegro > 0:
            if metodo == 'CTA_CTE':
                if not venta.cliente_id:
                    raise Exception("No se puede acreditar en Cuenta Corriente una venta sin cliente asignado.")

                suc_mov = venta.sucursal_id or current_user.sucursal_id

                # Registramos el movimiento en la cuenta corriente del cliente como DEVOLUCION
                nuevo_mov = MovimientoCtaCte(
                    cliente_id=venta.cliente_id,
                    venta_id=venta.id,
                    monto=-total_reintegro,
                    tipo='DEVOLUCION',
                    sucursal_id=suc_mov,
                    descripcion=f"Crédito por Devolución (con dto) - Venta #{venta.id}"
                )
                db.session.add(nuevo_mov)
                db.session.flush()

                # Verificamos si entre pagos reales y devoluciones la venta quedó completamente cubierta
                total_devs_venta = db.session.query(
                    func.sum(func.abs(MovimientoCtaCte.monto))
                ).filter(
                    MovimientoCtaCte.venta_id == venta.id,
                    MovimientoCtaCte.tipo == 'DEVOLUCION'
                ).scalar() or 0.0

                saldo_pendiente_venta = round(
                    float(venta.total or 0.0) - float(venta.total_pagado or 0.0) - float(total_devs_venta),
                    2
                )
                if saldo_pendiente_venta <= 0.01:
                    venta.esta_pagada = True
                    if hasattr(venta, 'estado'):
                        venta.estado = 'PAGADA'
            else:
                # Salida de dinero real de la caja física o virtual activa y autorizada
                caja = obtener_caja_autorizada(caja_id) if 'obtener_caja_autorizada' in globals() else Caja.query.get(caja_id)
                if not caja:
                    raise Exception("La caja seleccionada está inactiva o no pertenece a su sucursal.")

                caja.saldo_actual = round((caja.saldo_actual or 0.0) - total_reintegro, 2)
                mov_f = MovimientoFinanciero(
                    caja_id=caja.id,
                    monto=total_reintegro,
                    tipo='EGRESO',
                    motivo=f"Reintegro por Devolución (con dto) - Venta #{venta.id}",
                    metodo_detalle='DEVOLUCION',
                    usuario_id=current_user.id,
                    venta_id=venta.id
                )
                db.session.add(mov_f)

        db.session.commit()
        return jsonify({"status": "ok", "message": f"Se reintegraron ${total_reintegro:,.2f} con éxito."})

    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500
    
    
    
import io
from flask import send_file
import csv    
from datetime import datetime, date
from decimal import Decimal
from flask import render_template, request
from flask_login import login_required, current_user
from sqlalchemy import or_
from sqlalchemy.orm import joinedload

# Intentar importar modelos de compras reales de forma segura
try:
    from app.models import DetalleCompra, Compra
except Exception:
    try:
        from app.models.inventory import DetalleCompra, Compra
    except Exception:
        DetalleCompra, Compra = None, None


# Helper para limpiar y convertir números de forma ultra segura (soporta Decimal, float, int y strings con '$' o '%')
def parse_monto_seguro(val):
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, str):
        s = val.replace('$', '').replace('%', '').replace(' ', '').replace(',', '.').strip()
        try:
            return float(s)
        except (ValueError, TypeError):
            return 0.0
    return 0.0


def obtener_datos_compra_repuesto(d, detalle_compra_model=None):
    """
    Obtiene el costo unitario base y la alícuota de IVA compra
    inspeccionando el Repuesto y la última compra real registrada.
    """
    rep = getattr(d, 'repuesto', None)

    # 1. Costo unitario base
    costo_u = 0.0
    if rep:
        for attr in ['costo', 'precio_costo', 'costo_unitario', 'ultimo_costo', 'costo_base', 'precio_compra', 'costo_promedio']:
            c = parse_monto_seguro(getattr(rep, attr, None))
            if c > 0:
                costo_u = c
                break

    if costo_u == 0.0:
        for attr in ['costo', 'costo_unitario', 'precio_costo']:
            c = parse_monto_seguro(getattr(d, attr, None))
            if c > 0:
                costo_u = c
                break

    # 2. Detección de IVA Compras y Alícuota
    alicuota_iva = 0.0
    compra_con_iva = False

    # A) Buscar en el Repuesto (campo exacto del modelo: iva_porcentaje)
    if rep:
        raw_iva = getattr(rep, 'iva_porcentaje', None)
        if raw_iva is None:
            for attr_ali in ['porcentaje_iva', 'alicuota_iva', 'iva', 'alicuota', 'tasa_iva']:
                v = getattr(rep, attr_ali, None)
                if v is not None:
                    raw_iva = v
                    break

        num_iva = parse_monto_seguro(raw_iva)
        if num_iva > 0:
            compra_con_iva = True
            alicuota_iva = num_iva * 100.0 if num_iva < 1.0 else num_iva

        # Si viene como indicador booleano o texto afirmativo
        if not compra_con_iva:
            for attr_flag in ['compra_con_iva', 'con_iva', 'iva_compras', 'comprado_con_iva', 'aplica_iva', 'lleva_iva', 'con_factura']:
                v_flag = getattr(rep, attr_flag, None)
                if v_flag is True or str(v_flag).strip().lower() in ('si', 's', 'true', '1', 'con iva', 'con_iva'):
                    compra_con_iva = True
                    alicuota_iva = 21.0
                    break

        # Búsqueda en __dict__ del repuesto
        if not compra_con_iva:
            for k, val_k in getattr(rep, '__dict__', {}).items():
                if not k.startswith('_') and any(term in k.lower() for term in ['iva_porc', 'porc_iva', 'alicuota', 'compra_con_iva', 'con_iva']):
                    num_k = parse_monto_seguro(val_k)
                    if num_k > 0:
                        compra_con_iva = True
                        alicuota_iva = num_k * 100.0 if num_k < 1.0 else num_k
                        break
                    elif val_k is True or str(val_k).strip().lower() in ('si', 's', 'true', '1'):
                        compra_con_iva = True
                        alicuota_iva = 21.0
                        break

    # B) Buscar en la última COMPRA REAL registrada para este repuesto (DetalleCompra)
    if detalle_compra_model and getattr(d, 'repuesto_id', None):
        try:
            ultimo_det = detalle_compra_model.query.filter_by(
                repuesto_id=d.repuesto_id
            ).order_by(detalle_compra_model.id.desc()).first()

            if ultimo_det:
                # Si no teníamos costo_u, tomar el costo real pactado en la compra
                if costo_u == 0.0:
                    for attr in ['costo', 'precio_costo', 'costo_unitario', 'precio_unitario']:
                        c = parse_monto_seguro(getattr(ultimo_det, attr, None))
                        if c > 0:
                            costo_u = c
                            break

                # Buscar iva_porcentaje en la compra real
                for attr_ali in ['iva_porcentaje', 'porcentaje_iva', 'alicuota_iva', 'iva', 'alicuota']:
                    v = getattr(ultimo_det, attr_ali, None)
                    num_v = parse_monto_seguro(v)
                    if num_v > 0:
                        compra_con_iva = True
                        alicuota_iva = num_v * 100.0 if num_v < 1.0 else num_v
                        break
                    elif v is True or str(v).strip().lower() in ('si', 's', 'true', '1'):
                        compra_con_iva = True
                        alicuota_iva = 21.0
                        break

                # Si la cabecera de la compra indica Factura A o con IVA
                if not compra_con_iva and hasattr(ultimo_det, 'compra') and ultimo_det.compra:
                    c_obj = ultimo_det.compra
                    tipo_c = str(getattr(c_obj, 'tipo_comprobante', '') or getattr(c_obj, 'tipo_factura', '')).upper()
                    if 'FACTURA A' in tipo_c or tipo_c == 'A' or 'CON IVA' in tipo_c:
                        compra_con_iva = True
                        alicuota_iva = 21.0
                    else:
                        num_c = parse_monto_seguro(getattr(c_obj, 'iva_porcentaje', None))
                        if num_c > 0:
                            compra_con_iva = True
                            alicuota_iva = num_c * 100.0 if num_c < 1.0 else num_c
        except Exception:
            pass

    # C) Buscar en relación ORM del repuesto (detalles_compra / compras)
    if not compra_con_iva and rep:
        for rel in ['detalles_compra', 'compras', 'detalles_compras']:
            detalles_comp = getattr(rep, rel, None)
            if detalles_comp:
                try:
                    ultimo = list(detalles_comp)[-1]
                    for attr_ali in ['iva_porcentaje', 'porcentaje_iva', 'alicuota_iva', 'iva', 'alicuota']:
                        num_v = parse_monto_seguro(getattr(ultimo, attr_ali, None))
                        if num_v > 0:
                            compra_con_iva = True
                            alicuota_iva = num_v * 100.0 if num_v < 1.0 else num_v
                            break
                    if costo_u == 0.0:
                        for attr in ['costo', 'precio_costo', 'costo_unitario', 'precio_unitario']:
                            c = parse_monto_seguro(getattr(ultimo, attr, None))
                            if c > 0:
                                costo_u = c
                                break
                except Exception:
                    pass
                if compra_con_iva:
                    break

    return costo_u, compra_con_iva, alicuota_iva


@admin_bp.route('/reportes/rentabilidad-ventas')
@login_required
@roles_required('admin', 'superadmin')
def reporte_rentabilidad_ventas():
    # 1. Filtros de Fecha, Sucursal y Cliente
    desde_str = request.args.get('desde', date.today().replace(day=1).strftime('%Y-%m-%d'))
    hasta_str = request.args.get('hasta', date.today().strftime('%Y-%m-%d'))
    f_sucursal = request.args.get('sucursal_id', type=int)
    f_cliente = request.args.get('cliente_id', type=int)
    formato_export = request.args.get('export', '').lower().strip()

    try:
        desde = datetime.strptime(desde_str, '%Y-%m-%d')
    except Exception:
        desde = datetime.combine(date.today().replace(day=1), datetime.min.time())
        desde_str = desde.strftime('%Y-%m-%d')

    try:
        hasta = datetime.strptime(hasta_str + " 23:59:59", '%Y-%m-%d %H:%M:%S')
    except Exception:
        hasta = datetime.combine(date.today(), datetime.max.time())
        hasta_str = date.today().strftime('%Y-%m-%d')

    if current_user.rol == 'admin':
        f_sucursal = current_user.sucursal_id

    # 2. Consulta de Ventas del período con relaciones precargadas
    query = Venta.query.options(
        joinedload(Venta.cliente),
        joinedload(Venta.sucursal),
        joinedload(Venta.detalles).joinedload(DetalleVenta.repuesto)
    ).filter(Venta.fecha.between(desde, hasta))

    if f_sucursal:
        query = query.filter(Venta.sucursal_id == f_sucursal)
    if f_cliente:
        query = query.filter(Venta.cliente_id == f_cliente)

    ventas = query.order_by(Venta.fecha.desc()).all()

    # 3. Procesar ítems vendidos
    items_reporte = []
    total_venta_bruto = 0.0
    total_descuentos = 0.0
    total_costo_base = 0.0
    total_costo_total = 0.0      # Costo Base + IVA Compras
    total_iva_compras = 0.0
    total_unidades = 0

    for v in ventas:
        detalles_venta = list(v.detalles or [])
        if not detalles_venta:
            continue

        suma_bruta_comprobante = sum(
            (int(det.cantidad or 0) * parse_monto_seguro(det.precio_unitario))
            for det in detalles_venta
        )

        # -------------------------------------------------------------
        # 3.A. DETECCIÓN DEL DESCUENTO A NIVEL VENTA (CABECERA)
        # -------------------------------------------------------------
        desc_global_venta = 0.0

        for attr in ['descuento', 'descuento_monto', 'monto_descuento', 'total_descuento', 'bonificacion', 'monto_bonificacion']:
            val = parse_monto_seguro(getattr(v, attr, None))
            if val > 0:
                es_porc = (
                    getattr(v, 'tipo_descuento', '') in ('PORCENTAJE', '%', 'porcentaje') or
                    getattr(v, 'es_porcentaje', False) or
                    (hasattr(v, 'porcentaje_descuento') and parse_monto_seguro(getattr(v, 'porcentaje_descuento')) == val)
                )
                if es_porc:
                    desc_global_venta = suma_bruta_comprobante * (val / 100.0)
                else:
                    desc_global_venta = val
                break

        if desc_global_venta == 0.0:
            for attr in ['porcentaje_descuento', 'descuento_porcentaje', 'descuento_porc', 'porc_descuento', 'porc_desc', 'porcentaje_bonificacion']:
                val = parse_monto_seguro(getattr(v, attr, None))
                if val > 0:
                    desc_global_venta = suma_bruta_comprobante * (val / 100.0)
                    break

        if desc_global_venta == 0.0:
            for k, val_raw in getattr(v, '__dict__', {}).items():
                if not k.startswith('_') and any(t in k.lower() for t in ['desc', 'dto', 'bonif']):
                    val = parse_monto_seguro(val_raw)
                    if val > 0:
                        if 'porc' in k.lower() or '%' in k.lower() or val <= 100.0:
                            desc_global_venta = suma_bruta_comprobante * (val / 100.0)
                        else:
                            desc_global_venta = val
                        break

        if desc_global_venta == 0.0 and suma_bruta_comprobante > 0:
            for attr in ['total', 'total_venta', 'monto_total', 'importe_total', 'total_final', 'monto', 'importe']:
                val_total = parse_monto_seguro(getattr(v, attr, None))
                if 0 < val_total < (suma_bruta_comprobante - 0.05):
                    desc_global_venta = suma_bruta_comprobante - val_total
                    break

        # -------------------------------------------------------------
        # 3.B. PROCESAR CADA LÍNEA / ÍTEM DE LA VENTA
        # -------------------------------------------------------------
        for d in detalles_venta:
            cant = int(d.cantidad or 0)
            precio_u = parse_monto_seguro(d.precio_unitario)

            costo_u, compra_con_iva, alicuota_iva = obtener_datos_compra_repuesto(d, DetalleCompra)

            subtotal_bruto = cant * precio_u
            subtotal_costo_base = cant * costo_u

            # DESCUENTO EN EL ÍTEM
            desc_item = 0.0

            for attr in ['descuento', 'descuento_monto', 'monto_descuento', 'dto', 'bonificacion', 'monto_bonificacion']:
                val = parse_monto_seguro(getattr(d, attr, None))
                if val > 0:
                    if getattr(d, 'tipo_descuento', '') in ('PORCENTAJE', '%', 'porcentaje') or getattr(d, 'es_porcentaje', False):
                        desc_item = subtotal_bruto * (val / 100.0)
                    elif val <= 100.0 and (val < subtotal_bruto) and hasattr(d, 'porcentaje_descuento'):
                        desc_item = subtotal_bruto * (val / 100.0)
                    else:
                        desc_item = val
                    break

            if desc_item == 0.0:
                for attr in ['porcentaje_descuento', 'descuento_porcentaje', 'descuento_porc', 'porc_descuento', 'porc_desc', 'dto']:
                    val = parse_monto_seguro(getattr(d, attr, None))
                    if val > 0:
                        desc_item = subtotal_bruto * (val / 100.0)
                        break

            if desc_item == 0.0 and subtotal_bruto > 0:
                for attr in ['subtotal', 'total', 'importe', 'monto', 'total_linea', 'subtotal_neto']:
                    val_sub = parse_monto_seguro(getattr(d, attr, None))
                    if 0 < val_sub < (subtotal_bruto - 0.05):
                        desc_item = subtotal_bruto - val_sub
                        break

            if desc_item == 0.0:
                for k, val_raw in getattr(d, '__dict__', {}).items():
                    if not k.startswith('_') and any(t in k.lower() for t in ['desc', 'dto', 'bonif']):
                        val = parse_monto_seguro(val_raw)
                        if val > 0:
                            if 'porc' in k.lower() or '%' in k.lower():
                                desc_item = subtotal_bruto * (val / 100.0)
                            else:
                                desc_item = val
                            break

            if desc_item == 0.0 and desc_global_venta > 0.0 and suma_bruta_comprobante > 0.0:
                desc_item = desc_global_venta * (subtotal_bruto / suma_bruta_comprobante)

            desc_item = round(desc_item, 2)
            subtotal_venta = max(0.0, round(subtotal_bruto - desc_item, 2))

            # IVA COMPRAS
            if compra_con_iva and alicuota_iva > 0 and subtotal_costo_base > 0:
                iva_compra_item = round(subtotal_costo_base * (alicuota_iva / 100.0), 2)
            else:
                iva_compra_item = 0.0
                compra_con_iva = False

            # COSTO TOTAL = BASE + IVA COMPRAS
            costo_total_linea = round(subtotal_costo_base + iva_compra_item, 2)
            ganancia_item = round(subtotal_venta - costo_total_linea, 2)

            if costo_total_linea > 0:
                margen_porc = round(((subtotal_venta / costo_total_linea) - 1) * 100, 2)
            elif subtotal_venta > 0:
                margen_porc = 100.0
            else:
                margen_porc = 0.0

            sku_proveedor_val = 'MANUAL'
            if d.repuesto:
                sku_proveedor_val = (
                    getattr(d.repuesto, 'sku_proveedor', None) or
                    getattr(d.repuesto, 'codigo_proveedor', None) or
                    getattr(d.repuesto, 'cod_proveedor', None) or
                    getattr(d.repuesto, 'sku', None) or
                    getattr(d.repuesto, 'codigo', None) or
                    f"ART-{d.repuesto.id}"
                )

            # Diccionario con soporte para ambos nombres de campos (evita KeyError)
            items_reporte.append({
                'fecha': v.fecha,
                'venta_id': v.id,
                'tipo_comp': v.tipo_comprobante or 'REMITO',
                'cliente': v.cliente.razon_social if v.cliente else 'Consumidor Final',
                'sucursal': v.sucursal.nombre if v.sucursal else 'S/D',
                'sku': sku_proveedor_val,
                'sku_proveedor': sku_proveedor_val,
                'nombre': d.nombre_item or (d.repuesto.nombre if d.repuesto else 'S/D'),
                'cantidad': cant,
                'costo_unitario': costo_u,
                'costo_total': costo_total_linea,
                'compra_con_iva': compra_con_iva,
                'alicuota_iva_compra': alicuota_iva,
                'iva_porcentaje': alicuota_iva,      # Alias seguro
                'iva_compra': iva_compra_item,
                'precio_unitario': precio_u,
                'venta_bruta': subtotal_bruto,
                'descuento': desc_item,
                'descuento_monto': desc_item,        # Alias seguro
                'venta_total': subtotal_venta,
                'subtotal_venta': subtotal_venta,    # Alias seguro
                'ganancia': ganancia_item,
                'margen_porc': margen_porc
            })

            total_venta_bruto += subtotal_bruto
            total_descuentos += desc_item
            total_costo_base += subtotal_costo_base
            total_costo_total += costo_total_linea
            total_iva_compras += iva_compra_item
            total_unidades += cant

    # 4. DEVOLUCIONES
    q_dev_caja = MovimientoFinanciero.query.filter(
        or_(
            MovimientoFinanciero.metodo_detalle == 'DEVOLUCION',
            MovimientoFinanciero.motivo.ilike('%Devolución%')
        ),
        MovimientoFinanciero.fecha.between(desde, hasta)
    )
    if f_sucursal:
        q_dev_caja = q_dev_caja.join(Caja).filter(Caja.sucursal_id == f_sucursal)

    q_dev_cta = MovimientoCtaCte.query.filter(
        or_(
            MovimientoCtaCte.tipo == 'DEVOLUCION',
            MovimientoCtaCte.descripcion.ilike('%Devolución%')
        ),
        MovimientoCtaCte.fecha.between(desde, hasta)
    )
    if f_sucursal:
        q_dev_cta = q_dev_cta.filter(MovimientoCtaCte.sucursal_id == f_sucursal)
    if f_cliente:
        q_dev_cta = q_dev_cta.filter(MovimientoCtaCte.cliente_id == f_cliente)

    devs_caja_monto = float(sum(parse_monto_seguro(m.monto) for m in q_dev_caja.all()) or 0.0)
    devs_cta_monto = float(sum(abs(parse_monto_seguro(m.monto)) for m in q_dev_cta.all()) or 0.0)
    total_devoluciones = devs_caja_monto + devs_cta_monto

    # 5. CÁLCULOS NETOS
    total_venta_neta_items = total_venta_bruto - total_descuentos
    venta_neta_real = total_venta_neta_items - total_devoluciones
    ganancia_neta_real = venta_neta_real - total_costo_total

    if total_costo_total > 0:
        margen_global_porc = round(((venta_neta_real / total_costo_total) - 1) * 100, 2)
    elif venta_neta_real > 0:
        margen_global_porc = 100.0
    else:
        margen_global_porc = 0.0

    margen_sobre_venta = round((ganancia_neta_real / venta_neta_real * 100), 2) if venta_neta_real > 0 else 0.0

    lista_devoluciones = []
    for dc in q_dev_caja.all():
        lista_devoluciones.append({
            'fecha': dc.fecha,
            'tipo': 'CAJA / EFECTIVO',
            'cuenta': dc.caja.nombre if dc.caja else 'Caja',
            'motivo': dc.motivo,
            'monto': parse_monto_seguro(dc.monto)
        })
    for dcta in q_dev_cta.all():
        lista_devoluciones.append({
            'fecha': dcta.fecha,
            'tipo': 'CTA CTE (CRÉDITO)',
            'cuenta': dcta.cliente.razon_social if dcta.cliente else 'Cliente',
            'motivo': dcta.descripcion,
            'monto': abs(parse_monto_seguro(dcta.monto))
        })

    # Diccionario 'totales' para que el Excel lo tenga disponible sin error
    totales = {
        'venta_bruta': round(total_venta_bruto, 2),
        'descuentos': round(total_descuentos, 2),
        'devoluciones': round(total_devoluciones, 2),
        'venta_neta': round(venta_neta_real, 2),
        'costo_total': round(total_costo_total, 2),
        'iva_compras': round(total_iva_compras, 2),
        'ganancia_neta': round(ganancia_neta_real, 2),
        'margen_global': margen_global_porc,
        'unidades': total_unidades
    }

    # -------------------------------------------------------------
    # 6. DESCARGA EXCEL GARANTIZADA (.xlsx con openpyxl o .csv Excel)
    # -------------------------------------------------------------
    def descargar_buffer(buffer_datos, nombre_archivo, tipo_mime):
        buffer_datos.seek(0)
        try:
            return send_file(
                buffer_datos,
                as_attachment=True,
                download_name=nombre_archivo,
                mimetype=tipo_mime
            )
        except TypeError:
            return send_file(
                buffer_datos,
                as_attachment=True,
                attachment_filename=nombre_archivo,
                mimetype=tipo_mime
            )

    if formato_export in ['excel', 'xlsx', 'csv']:
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment

            wb = openpyxl.Workbook()
            ws = wb.active
            ws.title = "Rentabilidad Ventas"

            header_fill = PatternFill(start_color="111827", end_color="111827", fill_type="solid")
            header_font = Font(name="Arial", size=9, bold=True, color="FFFFFF")
            iva_header_fill = PatternFill(start_color="0B3B48", end_color="0B3B48", fill_type="solid")
            desc_header_fill = PatternFill(start_color="4D3800", end_color="4D3800", fill_type="solid")
            total_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")

            headers = [
                "FECHA", "COMPROBANTE", "CLIENTE", "SUCURSAL", "SKU PROVEEDOR",
                "REPUESTO / DESCRIPCIÓN", "CANT", "COSTO U. ($)", "IVA COMPRA ($)",
                "% IVA COMP.", "COSTO TOT. c/ IVA ($)", "PRECIO U. ($)", "DESC. ($)",
                "VENTA NETA ($)", "GANANCIA ($)", "MARGEN (%)"
            ]
            ws.append(headers)

            for col_idx, cell in enumerate(ws[1], start=1):
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center")
                if col_idx in [9, 10]:
                    cell.fill = iva_header_fill
                elif col_idx == 13:
                    cell.fill = desc_header_fill
                else:
                    cell.fill = header_fill

            for i in items_reporte:
                ws.append([
                    i['fecha'].strftime('%d/%m/%Y %H:%M') if i['fecha'] else '',
                    f"{i['tipo_comp']} #{i['venta_id']}",
                    i['cliente'],
                    i['sucursal'],
                    i['sku_proveedor'],
                    i['nombre'],
                    i['cantidad'],
                    i['costo_unitario'],
                    i['iva_compra'],
                    (i['iva_porcentaje'] / 100.0) if i['iva_porcentaje'] else 0.0,
                    i['costo_total'],
                    i['precio_unitario'],
                    i['descuento'],
                    i['venta_total'],
                    i['ganancia'],
                    (i['margen_porc'] / 100.0) if i['margen_porc'] else 0.0
                ])

            for row in ws.iter_rows(min_row=2, max_row=ws.max_row):
                row[6].number_format = '#,##0'
                row[6].alignment = Alignment(horizontal="center")
                for col_idx in [7, 8, 10, 11, 12, 13, 14]:
                    row[col_idx].number_format = '$#,##0.00'
                    row[col_idx].alignment = Alignment(horizontal="right")
                row[9].number_format = '0.0%'
                row[9].alignment = Alignment(horizontal="right")
                row[15].number_format = '0.00%'
                row[15].alignment = Alignment(horizontal="right")

            ws.append([
                "TOTALES GENERALES", "", "", "", "", "",
                totales['unidades'],
                "-",
                totales['iva_compras'],
                "",
                totales['costo_total'],
                "-",
                totales['descuentos'],
                totales['venta_neta'],
                totales['ganancia_neta'],
                (totales['margen_global'] / 100.0)
            ])

            last_row = ws.max_row
            ws.merge_cells(start_row=last_row, start_column=1, end_row=last_row, end_column=6)
            for cell in ws[last_row]:
                cell.font = Font(name="Arial", size=9, bold=True, color="FFFFFF")
                cell.fill = total_fill
            ws.cell(row=last_row, column=7).alignment = Alignment(horizontal="center")
            ws.cell(row=last_row, column=7).number_format = '#,##0'
            for col_idx in [9, 11, 13, 14, 15]:
                c = ws.cell(row=last_row, column=col_idx)
                c.number_format = '$#,##0.00'
                c.alignment = Alignment(horizontal="right")
            ws.cell(row=last_row, column=16).number_format = '0.00%'
            ws.cell(row=last_row, column=16).alignment = Alignment(horizontal="right")

            for col in ws.columns:
                max_len = max(len(str(cell.value or '')) for cell in col)
                col_letter = openpyxl.utils.get_column_letter(col[0].column)
                ws.column_dimensions[col_letter].width = max(max_len + 3, 11)

            output = io.BytesIO()
            wb.save(output)
            filename = f"Rentabilidad_Ventas_{desde_str}_al_{hasta_str}.xlsx"
            return descargar_buffer(
                output,
                filename,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            )

        except Exception as e:
            current_app.logger.warning(f"Fallback a CSV por error en openpyxl: {e}")
            si = io.StringIO()
            si.write('\ufeff')
            cw = csv.writer(si, delimiter=';')

            cw.writerow([
                "FECHA", "COMPROBANTE", "CLIENTE", "SUCURSAL", "SKU PROVEEDOR",
                "REPUESTO / DESCRIPCIÓN", "CANT", "COSTO UNITARIO", "IVA COMPRA",
                "% IVA COMP.", "COSTO TOTAL (c/ IVA)", "PRECIO UNITARIO", "DESCUENTO",
                "VENTA TOTAL", "GANANCIA", "MARGEN %"
            ])

            for i in items_reporte:
                cw.writerow([
                    i['fecha'].strftime('%d/%m/%Y %H:%M') if i['fecha'] else '',
                    f"{i['tipo_comp']} #{i['venta_id']}",
                    i['cliente'],
                    i['sucursal'],
                    i['sku_proveedor'],
                    i['nombre'],
                    i['cantidad'],
                    str(i['costo_unitario']).replace('.', ','),
                    str(i['iva_compra']).replace('.', ','),
                    f"{i['iva_porcentaje']}%",
                    str(i['costo_total']).replace('.', ','),
                    str(i['precio_unitario']).replace('.', ','),
                    str(i['descuento']).replace('.', ','),
                    str(i['venta_total']).replace('.', ','),
                    str(i['ganancia']).replace('.', ','),
                    f"{i['margen_porc']}%"
                ])

            cw.writerow([
                "TOTALES GENERALES", "", "", "", "", "",
                totales['unidades'],
                "-",
                str(totales['iva_compras']).replace('.', ','),
                "",
                str(totales['costo_total']).replace('.', ','),
                "-",
                str(totales['descuentos']).replace('.', ','),
                str(totales['venta_neta']).replace('.', ','),
                str(totales['ganancia_neta']).replace('.', ','),
                f"{totales['margen_global']}%"
            ])

            output_bytes = io.BytesIO(si.getvalue().encode('utf-8-sig'))
            filename = f"Rentabilidad_Ventas_{desde_str}_al_{hasta_str}.csv"
            return descargar_buffer(
                output_bytes,
                filename,
                "text/csv"
            )

    sucursales = Sucursal.query.filter_by(activo=True).all()
    clientes = Cliente.query.filter_by(activo=True).order_by(Cliente.razon_social).all()

    return render_template('admin/reporte_rentabilidad_ventas.html',
                           items=items_reporte,
                           totales=totales,
                           total_venta_bruto=total_venta_bruto,
                           total_descuentos=total_descuentos,
                           total_costo_base=total_costo_base,
                           total_costo=total_costo_total,
                           total_iva_compras=total_iva_compras,
                           total_devoluciones=total_devoluciones,
                           devs_caja_monto=devs_caja_monto,
                           devs_cta_monto=devs_cta_monto,
                           total_venta=venta_neta_real,
                           ganancia_global=ganancia_neta_real,
                           margen_global=margen_global_porc,
                           margen_sobre_venta=margen_sobre_venta,
                           total_unidades=total_unidades,
                           devoluciones=lista_devoluciones,
                           sucursales=sucursales,
                           clientes=clientes,
                           filtros={
                               'desde': desde_str,
                               'hasta': hasta_str,
                               'sucursal_id': f_sucursal,
                               'cliente_id': f_cliente
                           })
    
    
    
@admin_bp.route('/proveedores/editar-rapido/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def editar_proveedor_rapido(id):
    proveedor = Proveedor.query.get_or_404(id)
    
    try:
        proveedor.razon_social = request.form.get('razon_social', proveedor.razon_social).strip().upper()
        proveedor.cuit = request.form.get('cuit', proveedor.cuit).strip()
        proveedor.telefono = request.form.get('telefono', proveedor.telefono).strip()
        proveedor.direccion = request.form.get('direccion', proveedor.direccion).strip()
        #proveedor.email = request.form.get('email', proveedor.email).strip()

        db.session.commit()
        flash(f'Datos del proveedor "{proveedor.razon_social}" actualizados con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar el proveedor: {str(e)}', 'danger')

    # Redirige de regreso al detalle de este mismo proveedor
    return redirect(url_for('admin.detalle_cta_cte_proveedor', id=id))



@admin_bp.route('/cta-cte/editar-rapido/<int:id>', methods=['POST'])
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def editar_cliente_rapido(id):
    cliente = Cliente.query.get_or_404(id)
    
    try:
        cliente.razon_social = request.form.get('razon_social', cliente.razon_social).strip().upper()
        cliente.cuit = request.form.get('cuit', cliente.cuit).strip()
        cliente.telefono = request.form.get('telefono', cliente.telefono).strip()
        #cliente.direccion = request.form.get('direccion', cliente.direccion).strip()
        #cliente.email = request.form.get('email', cliente.email).strip()

        db.session.commit()
        flash(f'Datos del cliente "{cliente.razon_social}" actualizados con éxito.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Error al actualizar los datos del cliente: {str(e)}', 'danger')

    # Redirige de regreso a la misma ficha de detalle del cliente
    return redirect(url_for('admin.detalle_cta_cte', cliente_id=id))




#Reporte se stock integral

# Asegúrate de tener importados tus modelos base y decoradores:
# from app.utils.security import roles_required
# from app.models import Repuesto, Venta, DetalleVenta, Sucursal, Cliente




@admin_bp.route('/reportes/stock-integral')
@login_required
@roles_required('admin', 'superadmin')
def reporte_stock_integral():
    import io
    import csv
    import app.models as app_models
    from sqlalchemy import or_, text

    # Modelos opcionales detectados dinámicamente
    Compra = getattr(app_models, 'Compra', None)
    DetalleCompra = getattr(app_models, 'DetalleCompra', None)
    Proveedor = getattr(app_models, 'Proveedor', None)
    StockSucursal = getattr(app_models, 'StockSucursal', None)
    MovimientoStock = getattr(app_models, 'MovimientoStock', None)
    RepuestoProveedor = getattr(app_models, 'RepuestoProveedor', None)
    MovimientoCtaCteProveedor = getattr(app_models, 'MovimientoCtaCteProveedor', None)

    # -------------------------------------------------------------
    # 1. CAPTURA DE TODOS LOS FILTROS
    # -------------------------------------------------------------
    desde_str = request.args.get('desde', date.today().replace(day=1).strftime('%Y-%m-%d'))
    hasta_str = request.args.get('hasta', date.today().strftime('%Y-%m-%d'))
    f_sucursal = request.args.get('sucursal_id', type=int)
    f_proveedor = request.args.get('proveedor_id', type=int)
    f_cliente = request.args.get('cliente_id', type=int)
    f_categoria = request.args.get('categoria', '').strip()
    f_marca = request.args.get('marca', '').strip()
    f_estado_stock = request.args.get('estado_stock', '').strip()
    f_actividad = request.args.get('actividad', '').strip()
    f_abc = request.args.get('clase_abc', '').strip()
    f_busqueda = request.args.get('q', '').strip().lower()
    f_orden = request.args.get('orden', 'venta_desc').strip()
    formato_export = request.args.get('export', '').lower().strip()

    try:
        desde = datetime.strptime(desde_str, '%Y-%m-%d')
    except Exception:
        desde = datetime.combine(date.today().replace(day=1), datetime.min.time())
        desde_str = desde.strftime('%Y-%m-%d')

    try:
        hasta = datetime.strptime(hasta_str + " 23:59:59", '%Y-%m-%d %H:%M:%S')
    except Exception:
        hasta = datetime.combine(date.today(), datetime.max.time())
        hasta_str = date.today().strftime('%Y-%m-%d')

    if hasta < desde:
        hasta = datetime.combine(desde.date(), datetime.max.time())
        hasta_str = desde.strftime('%Y-%m-%d')

    dias_periodo = max((hasta.date() - desde.date()).days + 1, 1)

    if getattr(current_user, 'rol', '') == 'admin' and getattr(current_user, 'sucursal_id', None):
        f_sucursal = current_user.sucursal_id

    # Helpers seguros de lectura
    def texto_attr(obj, attrs, default=''):
        for attr in attrs:
            val = getattr(obj, attr, None)
            if val is not None:
                s = str(val).strip()
                if s and s.lower() != 'none':
                    return s
        return default

    def texto_rel(obj, attrs, default='-'):
        for attr in attrs:
            val = getattr(obj, attr, None)
            if val is not None:
                if isinstance(val, str):
                    if val.strip():
                        return val.strip()
                else:
                    nombre = (
                        texto_attr(val, ['razon_social', 'nombre_fantasia', 'empresa', 'nombre', 'descripcion'], '')
                    )
                    if nombre:
                        return nombre
        return default

    def num_attr(obj, attrs, default=0.0):
        for attr in attrs:
            val = getattr(obj, attr, None)
            if val is not None:
                try:
                    return float(val)
                except Exception:
                    pass
        return float(default)

    def resolver_nombre_persona(obj, prefijo='Item'):
        if obj is None:
            return '-'
        nombre = texto_attr(obj, ['nombre'], '')
        apellido = texto_attr(obj, ['apellido'], '')
        if nombre and apellido:
            return f"{nombre} {apellido}".strip()
        resuelto = texto_attr(
            obj,
            ['razon_social', 'nombre_fantasia', 'nombre_completo', 'empresa', 'denominacion', 'nombre', 'apellido', 'titular', 'contacto'],
            ''
        )
        return resuelto if resuelto else f"{prefijo} #{getattr(obj, 'id', '')}"

    # -------------------------------------------------------------
    # 2. CATÁLOGO BASE DE REPUESTOS, PROVEEDORES Y STOCK ACTUAL
    # -------------------------------------------------------------
    r_query = Repuesto.query
    if f_sucursal and StockSucursal is None and hasattr(Repuesto, 'sucursal_id'):
        r_query = r_query.filter(Repuesto.sucursal_id == f_sucursal)
    repuestos = r_query.all()
    repuestos_ids_filtro = {r.id for r in repuestos}

    # Mapa opcional de SKU en tabla intermedia RepuestoProveedor si existiera
    sku_prov_rel_map = {}
    if RepuestoProveedor is not None:
        for rp in RepuestoProveedor.query.all():
            rid = getattr(rp, 'repuesto_id', None)
            if rid and rid not in sku_prov_rel_map:
                sku_rp = texto_attr(rp, ['sku_proveedor', 'codigo_proveedor', 'sku', 'codigo'], '')
                if sku_rp:
                    sku_prov_rel_map[rid] = sku_rp

    stock_actual_map = defaultdict(float)
    if StockSucursal is not None:
        ss_query = StockSucursal.query
        if f_sucursal and hasattr(StockSucursal, 'sucursal_id'):
            ss_query = ss_query.filter(StockSucursal.sucursal_id == f_sucursal)
        for ss in ss_query.all():
            rid = getattr(ss, 'repuesto_id', None)
            if rid:
                stock_actual_map[rid] += num_attr(ss, ['cantidad', 'stock', 'stock_actual'], 0.0)
    else:
        for r in repuestos:
            stock_actual_map[r.id] = num_attr(r, ['stock', 'stock_actual', 'cantidad'], 0.0)

    # -------------------------------------------------------------
    # 3. CONSULTA DE VENTAS (CON DESCUENTOS EXACTOS Y STOCK REAL)
    # -------------------------------------------------------------
    ventas_periodo_data = defaultdict(lambda: {
        'cant': 0.0, 'venta_bruta': 0.0, 'descuento': 0.0, 'venta_neta': 0.0,
        'costo_cmv': 0.0, 'num_ops': 0, 'ultima_fecha': None
    })
    ventas_periodo_tot_stock = defaultdict(float)  # Sin filtro de cliente para cálculo exacto de Stock Inicio
    ventas_post_hasta = defaultdict(float)         # Sin filtro de cliente para cálculo exacto de Stock Cierre
    ventas_diarias_map = defaultdict(lambda: {'venta': 0.0, 'costo': 0.0, 'unidades': 0.0})

    v_query = Venta.query.options(
        joinedload(Venta.detalles)
    ).filter(Venta.fecha >= desde)

    if f_sucursal and hasattr(Venta, 'sucursal_id'):
        v_query = v_query.filter(Venta.sucursal_id == f_sucursal)
    if hasattr(Venta, 'estado'):
        v_query = v_query.filter(~Venta.estado.in_(['ANULADA', 'anulada', 'CANCELADA', 'cancelada']))

    for v in v_query.all():
        es_nc = getattr(v, 'tipo_comprobante', '').upper() in ['NC', 'NOTA DE CREDITO', 'NOTA_CREDITO']
        signo = -1.0 if es_nc else 1.0
        detalles = list(getattr(v, 'detalles', []) or [])
        fecha_v = getattr(v, 'fecha', None)
        dia_key = fecha_v.strftime('%Y-%m-%d') if fecha_v else None
        coincide_cliente = (not f_cliente) or (getattr(v, 'cliente_id', None) == f_cliente)

        # Paso A: Calcular bruto y descuento por línea
        lineas_calc = []
        suma_neto_lineas = 0.0

        for d in detalles:
            rid = getattr(d, 'repuesto_id', None)
            if not rid:
                continue
            cant_abs = num_attr(d, ['cantidad'], 0.0)
            if cant_abs == 0:
                continue

            if fecha_v and fecha_v > hasta:
                ventas_post_hasta[rid] += cant_abs * signo
                continue

            precio_u = num_attr(d, ['precio_unitario', 'precio'], 0.0)
            costo_u_d = num_attr(d, ['costo_unitario', 'costo'], 0.0)
            bruto_linea = precio_u * cant_abs
            sub_guardado = num_attr(d, ['subtotal'], bruto_linea)

            # Detectar descuento de línea ($ o %)
            desc_linea_monto = num_attr(d, ['descuento_monto', 'monto_descuento', 'descuento_pesos'], 0.0)
            if desc_linea_monto == 0.0:
                pct_l = num_attr(d, ['descuento_porcentaje', 'porcentaje_descuento', 'descuento_pct'], 0.0)
                if pct_l > 0:
                    desc_linea_monto = bruto_linea * (pct_l / 100.0)
                else:
                    desc_raw = num_attr(d, ['descuento'], 0.0)
                    if desc_raw > 0:
                        if 0 < sub_guardado < bruto_linea and abs((bruto_linea * (1.0 - desc_raw / 100.0)) - sub_guardado) < 1.0:
                            desc_linea_monto = bruto_linea * (desc_raw / 100.0)
                        else:
                            desc_linea_monto = desc_raw
                    elif 0 < sub_guardado < bruto_linea:
                        desc_linea_monto = bruto_linea - sub_guardado

            neto_linea = max(bruto_linea - desc_linea_monto, 0.0)
            suma_neto_lineas += neto_linea
            lineas_calc.append({
                'rid': rid,
                'cant_abs': cant_abs,
                'bruto_linea': bruto_linea,
                'desc_linea': desc_linea_monto,
                'neto_linea': neto_linea,
                'costo_u_d': costo_u_d
            })

        if not lineas_calc:
            continue

        # Paso B: Detectar descuento global de la Venta ($ o % o diferencia contra Venta.total)
        desc_global = num_attr(v, ['descuento_monto', 'monto_descuento', 'descuento_pesos', 'descuento_total', 'bonificacion'], 0.0)
        if desc_global == 0.0:
            pct_g = num_attr(v, ['descuento_porcentaje', 'porcentaje_descuento', 'descuento_pct'], 0.0)
            if pct_g > 0:
                desc_global = suma_neto_lineas * (pct_g / 100.0)
            else:
                desc_g_raw = num_attr(v, ['descuento'], 0.0)
                v_total_guardado = num_attr(v, ['total', 'monto_total', 'total_final'], 0.0)
                if desc_g_raw > 0:
                    if 0 < desc_g_raw <= 100 and v_total_guardado > 0 and abs((suma_neto_lineas * (1.0 - desc_g_raw / 100.0)) - v_total_guardado) < 2.0:
                        desc_global = suma_neto_lineas * (desc_g_raw / 100.0)
                    else:
                        desc_global = desc_g_raw
                elif v_total_guardado > 0 and suma_neto_lineas > (v_total_guardado + 0.05):
                    # Si el descuento se aplicó directo sobre Venta.total
                    desc_global = suma_neto_lineas - v_total_guardado

        # Paso C: Aplicar cantidades y descuentos prorrateados
        for lc in lineas_calc:
            rid = lc['rid']
            cant = lc['cant_abs'] * signo
            ventas_periodo_tot_stock[rid] += cant

            if not coincide_cliente:
                continue

            desc_prorr = ((lc['neto_linea'] / suma_neto_lineas) * desc_global) if (suma_neto_lineas > 0 and desc_global > 0) else 0.0
            desc_total_item = (lc['desc_linea'] + desc_prorr) * signo
            venta_bruta_item = lc['bruto_linea'] * signo
            venta_neta_item = venta_bruta_item - desc_total_item
            cmv_item = lc['costo_u_d'] * cant

            vp = ventas_periodo_data[rid]
            vp['cant'] += cant
            vp['venta_bruta'] += venta_bruta_item
            vp['descuento'] += desc_total_item
            vp['venta_neta'] += venta_neta_item
            vp['costo_cmv'] += cmv_item
            vp['num_ops'] += 1
            if vp['ultima_fecha'] is None or (fecha_v and fecha_v > vp['ultima_fecha']):
                vp['ultima_fecha'] = fecha_v

            if dia_key:
                ventas_diarias_map[dia_key]['venta'] += venta_neta_item
                ventas_diarias_map[dia_key]['costo'] += cmv_item
                ventas_diarias_map[dia_key]['unidades'] += cant

    # -------------------------------------------------------------
    # 4. CONSULTA DE COMPRAS (PERÍODO + POSTERIORES A HASTA)
    # -------------------------------------------------------------
    compras_periodo_data = defaultdict(lambda: {
        'cant': 0.0, 'costo_neto': 0.0, 'iva': 0.0, 'costo_total': 0.0,
        'ultimo_costo': 0.0, 'num_ops': 0, 'ultima_fecha': None
    })
    compras_periodo_tot_stock = defaultdict(float)
    compras_post_hasta = defaultdict(float)
    compras_diarias_map = defaultdict(lambda: {'total': 0.0, 'unidades': 0.0})

    if Compra is not None:
        fecha_col_compra = getattr(Compra, 'fecha', getattr(Compra, 'fecha_compra', None))
        if fecha_col_compra is not None:
            c_query = Compra.query
            if hasattr(Compra, 'detalles'):
                c_query = c_query.options(joinedload(Compra.detalles))
            c_query = c_query.filter(fecha_col_compra >= desde)

            if f_sucursal:
                if hasattr(Compra, 'sucursal_id'):
                    c_query = c_query.filter(Compra.sucursal_id == f_sucursal)
                else:
                    conds_suc_compra = []
                    if MovimientoCtaCteProveedor is not None and hasattr(MovimientoCtaCteProveedor, 'compra_id') and hasattr(MovimientoCtaCteProveedor, 'sucursal_id'):
                        compras_suc_cta_ids = db.session.query(MovimientoCtaCteProveedor.compra_id).filter(
                            MovimientoCtaCteProveedor.compra_id.isnot(None),
                            MovimientoCtaCteProveedor.sucursal_id == f_sucursal
                        )
                        conds_suc_compra.append(Compra.id.in_(compras_suc_cta_ids))

                        if DetalleCompra is not None and hasattr(Repuesto, 'sucursal_id'):
                            compras_con_cta_ids = db.session.query(MovimientoCtaCteProveedor.compra_id).filter(
                                MovimientoCtaCteProveedor.compra_id.isnot(None)
                            )
                            compras_det_sin_cta_ids = db.session.query(DetalleCompra.compra_id).join(
                                Repuesto, DetalleCompra.repuesto_id == Repuesto.id
                            ).filter(
                                Repuesto.sucursal_id == f_sucursal,
                                ~DetalleCompra.compra_id.in_(compras_con_cta_ids)
                            )
                            conds_suc_compra.append(Compra.id.in_(compras_det_sin_cta_ids))
                    elif DetalleCompra is not None and hasattr(Repuesto, 'sucursal_id'):
                        compras_det_ids = db.session.query(DetalleCompra.compra_id).join(
                            Repuesto, DetalleCompra.repuesto_id == Repuesto.id
                        ).filter(
                            Repuesto.sucursal_id == f_sucursal
                        )
                        conds_suc_compra.append(Compra.id.in_(compras_det_ids))

                    if conds_suc_compra:
                        c_query = c_query.filter(or_(*conds_suc_compra))
                    else:
                        c_query = c_query.filter(text("1=0"))

            if hasattr(Compra, 'estado'):
                c_query = c_query.filter(~Compra.estado.in_(['ANULADA', 'anulada', 'CANCELADA', 'cancelada']))

            for c in c_query.all():
                fecha_c = getattr(c, 'fecha', getattr(c, 'fecha_compra', None))
                dia_key = fecha_c.strftime('%Y-%m-%d') if fecha_c else None
                es_nc_comp = getattr(c, 'tipo_comprobante', '').upper() in ['NC', 'NOTA DE CREDITO', 'NOTA_CREDITO']
                signo_c = -1.0 if es_nc_comp else 1.0
                coincide_prov = (not f_proveedor) or (getattr(c, 'proveedor_id', None) == f_proveedor)
                detalles_c = list(getattr(c, 'detalles', []) or [])

                for dc in detalles_c:
                    rid = getattr(dc, 'repuesto_id', None)
                    if not rid:
                        continue
                    if f_sucursal and StockSucursal is None and rid not in repuestos_ids_filtro:
                        continue
                    cant_c = num_attr(dc, ['cantidad'], 0.0) * signo_c
                    if cant_c == 0:
                        continue

                    if fecha_c and fecha_c > hasta:
                        compras_post_hasta[rid] += cant_c
                    elif fecha_c and desde <= fecha_c <= hasta:
                        compras_periodo_tot_stock[rid] += cant_c
                        if not coincide_prov:
                            continue

                        costo_u_c = num_attr(dc, ['costo_unitario', 'precio_unitario', 'costo'], 0.0)
                        iva_pct_c = num_attr(dc, ['iva_porcentaje', 'alicuota_iva'], 21.0)
                        neto_c = costo_u_c * cant_c
                        iva_c = neto_c * (iva_pct_c / 100.0)
                        total_c = num_attr(dc, ['subtotal_con_iva'], neto_c + iva_c)

                        cp = compras_periodo_data[rid]
                        cp['cant'] += cant_c
                        cp['costo_neto'] += neto_c
                        cp['iva'] += iva_c
                        cp['costo_total'] += total_c
                        cp['num_ops'] += 1
                        if cp['ultima_fecha'] is None or fecha_c >= cp['ultima_fecha']:
                            cp['ultima_fecha'] = fecha_c
                            cp['ultimo_costo'] = costo_u_c

                        if dia_key:
                            compras_diarias_map[dia_key]['total'] += total_c
                            compras_diarias_map[dia_key]['unidades'] += cant_c

    # -------------------------------------------------------------
    # 5. AJUSTES / TRANSFERENCIAS OPCIONALES (MovimientoStock)
    # -------------------------------------------------------------
    ajustes_periodo = defaultdict(float)
    ajustes_post_hasta = defaultdict(float)
    if MovimientoStock is not None and hasattr(MovimientoStock, 'fecha'):
        m_query = MovimientoStock.query.filter(MovimientoStock.fecha >= desde)
        if f_sucursal and hasattr(MovimientoStock, 'sucursal_id'):
            m_query = m_query.filter(MovimientoStock.sucursal_id == f_sucursal)
        for m in m_query.all():
            tipo_m = str(getattr(m, 'tipo', getattr(m, 'origen', ''))).upper()
            if any(k in tipo_m for k in ['VENTA', 'COMPRA']):
                continue
            rid = getattr(m, 'repuesto_id', None)
            if not rid:
                continue
            delta = num_attr(m, ['cantidad', 'diferencia'], 0.0)
            if any(k in tipo_m for k in ['EGRESO', 'SALIDA', 'BAJA', 'RESTA']) and delta > 0:
                delta = -delta
            fecha_m = getattr(m, 'fecha', None)
            if fecha_m and fecha_m > hasta:
                ajustes_post_hasta[rid] += delta
            elif fecha_m and desde <= fecha_m <= hasta:
                ajustes_periodo[rid] += delta

    # -------------------------------------------------------------
    # 6. CONSOLIDACIÓN POR REPUESTO (PRIORIDAD SKU PROVEEDOR)
    # -------------------------------------------------------------
    categorias_set = set()
    marcas_set = set()
    items_raw = []

    for r in repuestos:
        cat_nombre = texto_rel(r, ['categoria_obj', 'categoria', 'rubro'], 'Sin Categoría')
        marca_nombre = texto_rel(r, ['marca_obj', 'marca'], 'Genérica')
        prov_obj = getattr(r, 'proveedor_obj', None) or getattr(r, 'proveedor', None)
        prov_nombre = resolver_nombre_persona(prov_obj, 'Proveedor') if prov_obj and not isinstance(prov_obj, str) else (prov_obj or 'Sin Proveedor')
        prov_id_rep = getattr(r, 'proveedor_id', None)

        categorias_set.add(cat_nombre)
        marcas_set.add(marca_nombre)

        if f_categoria and cat_nombre != f_categoria:
            continue
        if f_marca and marca_nombre != f_marca:
            continue

        vp = ventas_periodo_data[r.id]
        cp = compras_periodo_data[r.id]

        # Filtro exacto por Proveedor (del repuesto o con compras en el período)
        if f_proveedor and (prov_id_rep != f_proveedor and cp['cant'] == 0):
            continue

        # Si hay cliente seleccionado, mostrar solo artículos vendidos a ese cliente
        if f_cliente and vp['num_ops'] == 0:
            continue

        # PRIORIDAD ABSOLUTA AL SKU DEL PROVEEDOR
        sku_proveedor = texto_attr(
            r,
            ['sku_proveedor', 'codigo_proveedor', 'cod_proveedor', 'sku_prov', 'codigo_fabricante', 'codigo_fabrica', 'nro_parte_proveedor'],
            ''
        ) or sku_prov_rel_map.get(r.id, '')
        codigo_interno = texto_attr(r, ['codigo', 'sku', 'codigo_interno'], f"ID-{r.id}")
        sku_mostrar = sku_proveedor if sku_proveedor else codigo_interno

        descripcion = texto_attr(r, ['nombre', 'descripcion'], 'Repuesto sin nombre')
        ubicacion = texto_attr(r, ['ubicacion', 'estanteria'], '-')

        if f_busqueda:
            haystack = f"{sku_mostrar} {codigo_interno} {descripcion} {cat_nombre} {marca_nombre} {prov_nombre}".lower()
            if f_busqueda not in haystack:
                continue

        stock_actual_hoy = stock_actual_map.get(r.id, num_attr(r, ['stock', 'stock_actual'], 0.0))
        stock_minimo = num_attr(r, ['stock_minimo', 'minimo'], 0.0)

        comp_cant = cp['cant']
        vent_cant = vp['cant']
        ajus_cant = ajustes_periodo[r.id]

        # Retroceso matemático real usando TODOS los movimientos de stock del artículo
        stock_cierre = stock_actual_hoy - compras_post_hasta[r.id] + ventas_post_hasta[r.id] - ajustes_post_hasta[r.id]
        stock_inicio = stock_cierre - compras_periodo_tot_stock[r.id] + ventas_periodo_tot_stock[r.id] - ajus_cant

        costo_base_u = num_attr(r, ['costo', 'costo_unitario'], 0.0)
        alicuota_iva = num_attr(r, ['iva_porcentaje', 'iva'], 21.0)
        costo_con_iva_u = costo_base_u * (1.0 + alicuota_iva / 100.0)
        precio_venta_u = num_attr(r, ['precio_venta', 'precio', 'precio_publico'], 0.0)

        costo_cmv = vp['costo_cmv'] if vp['costo_cmv'] != 0 else (vent_cant * costo_con_iva_u)
        venta_bruta = vp['venta_bruta']
        vent_descuento = vp['descuento']
        venta_neta = vp['venta_neta']
        ganancia = venta_neta - costo_cmv
        margen_pct = (ganancia / venta_neta * 100.0) if venta_neta != 0 else 0.0

        val_inicio_costo = stock_inicio * costo_con_iva_u
        val_cierre_costo = stock_cierre * costo_con_iva_u
        val_cierre_venta = stock_cierre * precio_venta_u

        stock_promedio = (max(stock_inicio, 0.0) + max(stock_cierre, 0.0)) / 2.0
        rotacion = (vent_cant / stock_promedio) if stock_promedio > 0 else (vent_cant if vent_cant > 0 else 0.0)
        venta_diaria_prom = vent_cant / dias_periodo
        dias_cobertura = (stock_cierre / venta_diaria_prom) if (venta_diaria_prom > 0 and stock_cierre > 0) else (999 if stock_cierre > 0 else 0)

        if stock_cierre <= 0:
            estado_code, estado_label = 'sin_stock', 'SIN STOCK'
        elif stock_minimo > 0 and stock_cierre <= stock_minimo:
            estado_code, estado_label = 'critico', 'CRÍTICO'
        elif vent_cant <= 0 and stock_cierre > 0:
            estado_code, estado_label = 'inmovilizado', 'INMOVILIZADO'
        elif stock_minimo > 0 and stock_cierre >= (stock_minimo * 4) and dias_cobertura > 90:
            estado_code, estado_label = 'sobrestock', 'SOBRESTOCK'
        else:
            estado_code, estado_label = 'optimo', 'ÓPTIMO'

        tiene_compra = comp_cant != 0
        tiene_venta = vent_cant != 0
        if f_actividad == 'con_movimiento' and not (tiene_compra or tiene_venta or ajus_cant != 0):
            continue
        elif f_actividad == 'solo_ventas' and not tiene_venta:
            continue
        elif f_actividad == 'solo_compras' and not tiene_compra:
            continue
        elif f_actividad == 'sin_movimiento' and (tiene_compra or tiene_venta or ajus_cant != 0):
            continue

        if f_estado_stock and estado_code != f_estado_stock:
            continue

        items_raw.append({
            'repuesto_id': r.id,
            'sku': sku_mostrar,
            'codigo_interno': codigo_interno,
            'descripcion': descripcion,
            'categoria': cat_nombre,
            'marca': marca_nombre,
            'proveedor': prov_nombre,
            'ubicacion': ubicacion,
            'stock_inicio': stock_inicio,
            'val_inicio_costo': val_inicio_costo,
            'comp_cant': comp_cant,
            'comp_neto': cp['costo_neto'],
            'comp_iva': cp['iva'],
            'comp_total': cp['costo_total'],
            'comp_ops': cp['num_ops'],
            'ultimo_costo_comp': cp['ultimo_costo'],
            'ultima_fecha_comp': cp['ultima_fecha'].strftime('%d/%m/%Y') if cp['ultima_fecha'] else '-',
            'vent_cant': vent_cant,
            'vent_bruta': venta_bruta,
            'vent_descuento': vent_descuento,
            'vent_total': venta_neta,
            'vent_ops': vp['num_ops'],
            'ultima_fecha_vent': vp['ultima_fecha'].strftime('%d/%m/%Y') if vp['ultima_fecha'] else '-',
            'costo_cmv': costo_cmv,
            'ganancia': ganancia,
            'margen_pct': margen_pct,
            'ajustes': ajus_cant,
            'stock_cierre': stock_cierre,
            'stock_actual_hoy': stock_actual_hoy,
            'stock_minimo': stock_minimo,
            'costo_base_u': costo_base_u,
            'alicuota_iva': alicuota_iva,
            'costo_con_iva_u': costo_con_iva_u,
            'precio_venta_u': precio_venta_u,
            'val_cierre_costo': val_cierre_costo,
            'val_cierre_venta': val_cierre_venta,
            'rotacion': rotacion,
            'dias_cobertura': dias_cobertura,
            'estado_code': estado_code,
            'estado_label': estado_label,
            'clase_abc': 'C'
        })

    # -------------------------------------------------------------
    # 7. CLASIFICACIÓN ABC (PARETO POR VENTAS NETAS $)
    # -------------------------------------------------------------
    total_ventas_abc = sum(max(i['vent_total'], 0.0) for i in items_raw)
    items_orden_abc = sorted(items_raw, key=lambda x: x['vent_total'], reverse=True)
    acumulado_abc = 0.0
    for item in items_orden_abc:
        if total_ventas_abc > 0 and item['vent_total'] > 0:
            acumulado_abc += item['vent_total']
            pct_acum = (acumulado_abc / total_ventas_abc) * 100.0
            if pct_acum <= 80.0:
                item['clase_abc'] = 'A'
            elif pct_acum <= 95.0:
                item['clase_abc'] = 'B'
            else:
                item['clase_abc'] = 'C'
        else:
            item['clase_abc'] = 'C'

    items_reporte = [i for i in items_raw if i['clase_abc'] == f_abc] if f_abc else items_raw

    # -------------------------------------------------------------
    # 8. ORDENAMIENTO FINAL
    # -------------------------------------------------------------
    orden_map = {
        'venta_desc': (lambda x: x['vent_total'], True),
        'ganancia_desc': (lambda x: x['ganancia'], True),
        'compra_desc': (lambda x: x['comp_total'], True),
        'val_cierre_desc': (lambda x: x['val_cierre_costo'], True),
        'stock_cierre_desc': (lambda x: x['stock_cierre'], True),
        'stock_inicio_desc': (lambda x: x['stock_inicio'], True),
        'rotacion_desc': (lambda x: x['rotacion'], True),
        'alfabetico': (lambda x: x['descripcion'].lower(), False),
    }
    key_fn, is_rev = orden_map.get(f_orden, (lambda x: x['vent_total'], True))
    items_reporte.sort(key=key_fn, reverse=is_rev)

    # -------------------------------------------------------------
    # 9. TOTALES CONSOLIDADOS Y GRÁFICAS
    # -------------------------------------------------------------
    totales = {
        'items_count': len(items_reporte),
        'stock_inicio_u': sum(i['stock_inicio'] for i in items_reporte),
        'val_inicio_costo': sum(i['val_inicio_costo'] for i in items_reporte),
        'comp_cant': sum(i['comp_cant'] for i in items_reporte),
        'comp_neto': sum(i['comp_neto'] for i in items_reporte),
        'comp_iva': sum(i['comp_iva'] for i in items_reporte),
        'comp_total': sum(i['comp_total'] for i in items_reporte),
        'vent_cant': sum(i['vent_cant'] for i in items_reporte),
        'vent_bruta': sum(i['vent_bruta'] for i in items_reporte),
        'vent_descuento': sum(i['vent_descuento'] for i in items_reporte),
        'vent_total': sum(i['vent_total'] for i in items_reporte),
        'costo_cmv': sum(i['costo_cmv'] for i in items_reporte),
        'ganancia': sum(i['ganancia'] for i in items_reporte),
        'stock_cierre_u': sum(i['stock_cierre'] for i in items_reporte),
        'val_cierre_costo': sum(i['val_cierre_costo'] for i in items_reporte),
        'val_cierre_venta': sum(i['val_cierre_venta'] for i in items_reporte),
        'sin_stock_count': sum(1 for i in items_reporte if i['estado_code'] == 'sin_stock'),
        'critico_count': sum(1 for i in items_reporte if i['estado_code'] == 'critico'),
        'inmovilizado_count': sum(1 for i in items_reporte if i['estado_code'] == 'inmovilizado'),
    }
    totales['margen_promedio'] = (totales['ganancia'] / totales['vent_total'] * 100.0) if totales['vent_total'] != 0 else 0.0
    totales['variacion_stock_u'] = totales['stock_cierre_u'] - totales['stock_inicio_u']
    totales['variacion_val_costo'] = totales['val_cierre_costo'] - totales['val_inicio_costo']

    fechas_labels, compras_diarias, ventas_diarias, ganancias_diarias = [], [], [], []
    unidades_comp_diarias, unidades_vent_diarias, evolucion_diaria_rows = [], [], []
    cursor_dia = desde.date()
    fin_dia = hasta.date()
    while cursor_dia <= fin_dia:
        dk = cursor_dia.strftime('%Y-%m-%d')
        c_dia = compras_diarias_map[dk]
        v_dia = ventas_diarias_map[dk]
        g_dia = v_dia['venta'] - v_dia['costo']

        fechas_labels.append(cursor_dia.strftime('%d/%m'))
        compras_diarias.append(round(c_dia['total'], 2))
        ventas_diarias.append(round(v_dia['venta'], 2))
        ganancias_diarias.append(round(g_dia, 2))
        unidades_comp_diarias.append(round(c_dia['unidades'], 2))
        unidades_vent_diarias.append(round(v_dia['unidades'], 2))

        evolucion_diaria_rows.append({
            'fecha': cursor_dia.strftime('%d/%m/%Y'),
            'comp_u': c_dia['unidades'],
            'comp_total': c_dia['total'],
            'vent_u': v_dia['unidades'],
            'vent_total': v_dia['venta'],
            'ganancia': g_dia
        })
        cursor_dia += timedelta(days=1)

    top_ventas = sorted(items_reporte, key=lambda x: x['vent_total'], reverse=True)[:10]
    top_stock = sorted(items_reporte, key=lambda x: x['val_cierre_costo'], reverse=True)[:10]

    estados_orden = [
        ('optimo', 'Óptimo'),
        ('critico', 'Crítico'),
        ('sin_stock', 'Sin Stock'),
        ('inmovilizado', 'Inmovilizado'),
        ('sobrestock', 'Sobrestock')
    ]
    estados_counts = [sum(1 for i in items_reporte if i['estado_code'] == k) for k, _ in estados_orden]

    cat_agg = defaultdict(lambda: {'val_ini': 0.0, 'compras': 0.0, 'ventas': 0.0, 'val_cie': 0.0})
    for i in items_reporte:
        ca = cat_agg[i['categoria']]
        ca['val_ini'] += i['val_inicio_costo']
        ca['compras'] += i['comp_total']
        ca['ventas'] += i['vent_total']
        ca['val_cie'] += i['val_cierre_costo']
    top_cats = sorted(cat_agg.items(), key=lambda x: x[1]['val_cie'] + x[1]['ventas'], reverse=True)[:8]

    abc_clases = ['A', 'B', 'C']
    graficas_data = {
        'fechas_labels': fechas_labels,
        'compras_diarias': compras_diarias,
        'ventas_diarias': ventas_diarias,
        'ganancias_diarias': ganancias_diarias,
        'unidades_comp_diarias': unidades_comp_diarias,
        'unidades_vent_diarias': unidades_vent_diarias,
        'top_ventas_labels': [i['descripcion'][:24] for i in top_ventas],
        'top_ventas_monto': [round(i['vent_total'], 2) for i in top_ventas],
        'top_ventas_ganancia': [round(i['ganancia'], 2) for i in top_ventas],
        'top_stock_labels': [i['descripcion'][:24] for i in top_stock],
        'top_stock_val_costo': [round(i['val_cierre_costo'], 2) for i in top_stock],
        'top_stock_val_venta': [round(i['val_cierre_venta'], 2) for i in top_stock],
        'estados_labels': [lbl for _, lbl in estados_orden],
        'estados_counts': estados_counts,
        'cat_labels': [k[:18] for k, _ in top_cats],
        'cat_val_ini': [round(v['val_ini'], 2) for _, v in top_cats],
        'cat_compras': [round(v['compras'], 2) for _, v in top_cats],
        'cat_ventas': [round(v['ventas'], 2) for _, v in top_cats],
        'cat_val_cie': [round(v['val_cie'], 2) for _, v in top_cats],
        'abc_labels': ['Clase A (80% Vtas)', 'Clase B (15% Vtas)', 'Clase C (5% / Nula)'],
        'abc_ventas': [round(sum(i['vent_total'] for i in items_reporte if i['clase_abc'] == c), 2) for c in abc_clases],
        'abc_val_stock': [round(sum(i['val_cierre_costo'] for i in items_reporte if i['clase_abc'] == c), 2) for c in abc_clases],
    }

    def descargar_archivo(buffer, nombre_archivo, mimetype):
        buffer.seek(0)
        try:
            return send_file(buffer, as_attachment=True, download_name=nombre_archivo, mimetype=mimetype)
        except TypeError:
            return send_file(buffer, as_attachment=True, attachment_filename=nombre_archivo, mimetype=mimetype)

    # -------------------------------------------------------------
    # 10. EXPORTACIÓN EXCEL (.xlsx MULTI-HOJA + FALLBACK CSV)
    # -------------------------------------------------------------
    if formato_export in ['excel', 'xlsx', 'csv']:
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment
            from openpyxl.utils import get_column_letter

            wb = openpyxl.Workbook()
            dark_fill = PatternFill(start_color="111827", end_color="111827", fill_type="solid")
            subdark_fill = PatternFill(start_color="1F2937", end_color="1F2937", fill_type="solid")
            comp_fill = PatternFill(start_color="0B3B48", end_color="0B3B48", fill_type="solid")
            vent_fill = PatternFill(start_color="4D3800", end_color="4D3800", fill_type="solid")
            cie_fill = PatternFill(start_color="064E3B", end_color="064E3B", fill_type="solid")
            header_font = Font(name="Segoe UI", size=9, bold=True, color="FFFFFF")
            data_font = Font(name="Segoe UI", size=9)
            bold_font = Font(name="Segoe UI", size=9, bold=True)

            ws1 = wb.active
            ws1.title = "Kardex Consolidado"
            headers = [
                "SKU PROVEEDOR", "CÓD. INTERNO", "REPUESTO / DESCRIPCIÓN", "CATEGORÍA", "MARCA", "PROVEEDOR", "UBICACIÓN",
                "STOCK INICIAL (U)", "VAL. INICIO COSTO ($)",
                "COMPRAS (U)", "COMPRAS NETO ($)", "IVA COMPRAS ($)", "COMPRAS TOTAL ($)", "ÚLT. COMPRA",
                "VENTAS (U)", "VENTA BRUTA ($)", "DESCUENTOS ($)", "VENTA NETA ($)", "CMV ($)", "GANANCIA ($)", "MARGEN (%)", "ÚLT. VENTA",
                "AJUSTES (U)", "STOCK CIERRE (U)", "STOCK HOY (U)", "STOCK MÍN.",
                "COSTO U. c/IVA ($)", "PRECIO VENTA U. ($)", "VAL. CIERRE COSTO ($)", "VAL. CIERRE VENTA ($)",
                "ROTACIÓN", "DÍAS COBERTURA", "ESTADO", "ABC"
            ]
            ws1.append(headers)
            ws1.row_dimensions[1].height = 26

            for idx, cell in enumerate(ws1[1], start=1):
                cell.font = header_font
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
                if 10 <= idx <= 14:
                    cell.fill = comp_fill
                elif 15 <= idx <= 22:
                    cell.fill = vent_fill
                elif 24 <= idx <= 30:
                    cell.fill = cie_fill
                else:
                    cell.fill = dark_fill

            for i in items_reporte:
                ws1.append([
                    i['sku'], i['codigo_interno'], i['descripcion'], i['categoria'], i['marca'], i['proveedor'], i['ubicacion'],
                    round(i['stock_inicio'], 2), round(i['val_inicio_costo'], 2),
                    round(i['comp_cant'], 2), round(i['comp_neto'], 2), round(i['comp_iva'], 2), round(i['comp_total'], 2), i['ultima_fecha_comp'],
                    round(i['vent_cant'], 2), round(i['vent_bruta'], 2), round(i['vent_descuento'], 2), round(i['vent_total'], 2),
                    round(i['costo_cmv'], 2), round(i['ganancia'], 2), f"{round(i['margen_pct'], 1)}%", i['ultima_fecha_vent'],
                    round(i['ajustes'], 2), round(i['stock_cierre'], 2), round(i['stock_actual_hoy'], 2), round(i['stock_minimo'], 2),
                    round(i['costo_con_iva_u'], 2), round(i['precio_venta_u'], 2),
                    round(i['val_cierre_costo'], 2), round(i['val_cierre_venta'], 2),
                    round(i['rotacion'], 2),
                    '∞' if i['dias_cobertura'] >= 999 else round(i['dias_cobertura'], 0),
                    i['estado_label'], i['clase_abc']
                ])

            moneda_cols = {9, 11, 12, 13, 16, 17, 18, 19, 20, 27, 28, 29, 30}
            for row in ws1.iter_rows(min_row=2, max_row=ws1.max_row):
                for c_idx, cell in enumerate(row, start=1):
                    cell.font = data_font
                    if c_idx in moneda_cols:
                        cell.number_format = '$#,##0.00'
                        cell.alignment = Alignment(horizontal="right")
                    elif c_idx in {8, 10, 15, 21, 23, 24, 25, 26, 31, 32, 33, 34}:
                        cell.alignment = Alignment(horizontal="center")

            ws1.append([
                "TOTALES", "", f"{totales['items_count']} ítems", "", "", "", "",
                round(totales['stock_inicio_u'], 2), round(totales['val_inicio_costo'], 2),
                round(totales['comp_cant'], 2), round(totales['comp_neto'], 2), round(totales['comp_iva'], 2), round(totales['comp_total'], 2), "",
                round(totales['vent_cant'], 2), round(totales['vent_bruta'], 2), round(totales['vent_descuento'], 2), round(totales['vent_total'], 2),
                round(totales['costo_cmv'], 2), round(totales['ganancia'], 2), f"{round(totales['margen_promedio'], 1)}%", "",
                "", round(totales['stock_cierre_u'], 2), "", "",
                "", "", round(totales['val_cierre_costo'], 2), round(totales['val_cierre_venta'], 2),
                "", "", "", ""
            ])
            t_row = ws1.max_row
            for c_idx, cell in enumerate(ws1[t_row], start=1):
                cell.fill = subdark_fill
                cell.font = header_font
                if c_idx in moneda_cols:
                    cell.number_format = '$#,##0.00'
                    cell.alignment = Alignment(horizontal="right")

            for col in ws1.columns:
                max_len = max(len(str(c.value or '')) for c in col)
                ws1.column_dimensions[get_column_letter(col[0].column)].width = min(max(max_len + 3, 11), 38)

            ws2 = wb.create_sheet("Resumen KPIs")
            ws2.append(["REPORTE INTEGRAL DE STOCK, MOVIMIENTOS Y VALORIZACIÓN", ""])
            ws2['A1'].font = Font(name="Segoe UI", size=12, bold=True, color="FFFFFF")
            ws2['A1'].fill = dark_fill
            ws2['B1'].fill = dark_fill
            for lbl, val in [
                ("Período Analizado", f"{desde_str} al {hasta_str} ({dias_periodo} días)"),
                ("Total Ítems Analizados", totales['items_count']),
                ("Stock al Inicio (Unidades)", round(totales['stock_inicio_u'], 2)),
                ("Valorización Stock Inicio (Costo c/IVA)", round(totales['val_inicio_costo'], 2)),
                ("Unidades Compradas", round(totales['comp_cant'], 2)),
                ("Total Compras (c/IVA)", round(totales['comp_total'], 2)),
                ("Unidades Vendidas", round(totales['vent_cant'], 2)),
                ("Venta Bruta (sin desc.)", round(totales['vent_bruta'], 2)),
                ("Total Descuentos Aplicados", round(totales['vent_descuento'], 2)),
                ("Total Venta Neta", round(totales['vent_total'], 2)),
                ("Costo de Mercadería Vendida (CMV)", round(totales['costo_cmv'], 2)),
                ("Ganancia Bruta", round(totales['ganancia'], 2)),
                ("Margen Promedio (%)", f"{round(totales['margen_promedio'], 2)}%"),
                ("Stock al Cierre (Unidades)", round(totales['stock_cierre_u'], 2)),
                ("Valorización Stock Cierre (Costo c/IVA)", round(totales['val_cierre_costo'], 2)),
                ("Valorización Stock Cierre (Precio Venta)", round(totales['val_cierre_venta'], 2)),
            ]:
                ws2.append([lbl, val])
                ws2.cell(row=ws2.max_row, column=1).font = bold_font
                if isinstance(val, float):
                    ws2.cell(row=ws2.max_row, column=2).number_format = '$#,##0.00'
            ws2.column_dimensions['A'].width = 42
            ws2.column_dimensions['B'].width = 32

            ws3 = wb.create_sheet("Evolución Diaria")
            ws3.append(["FECHA", "COMPRAS (U)", "COMPRAS ($)", "VENTAS (U)", "VENTAS NETAS ($)", "GANANCIA ($)"])
            for cell in ws3[1]:
                cell.fill = dark_fill
                cell.font = header_font
            for er in evolucion_diaria_rows:
                ws3.append([er['fecha'], round(er['comp_u'], 2), round(er['comp_total'], 2), round(er['vent_u'], 2), round(er['vent_total'], 2), round(er['ganancia'], 2)])
            for row in ws3.iter_rows(min_row=2, max_row=ws3.max_row):
                for idx_c in [3, 5, 6]:
                    row[idx_c - 1].number_format = '$#,##0.00'
            for col in ws3.columns:
                ws3.column_dimensions[get_column_letter(col[0].column)].width = 16

            excel_buf = io.BytesIO()
            wb.save(excel_buf)
            return descargar_archivo(excel_buf, f"Stock_Integral_{desde_str}_al_{hasta_str}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        except Exception:
            csv_buf = io.StringIO()
            csv_buf.write('\ufeff')
            w = csv.writer(csv_buf, delimiter=';')
            w.writerow([
                "SKU PROVEEDOR", "REPUESTO", "CATEGORIA", "MARCA", "PROVEEDOR",
                "STK INICIO", "VAL INICIO ($)", "COMPRAS (U)", "COMPRAS ($)",
                "VENTAS (U)", "VENTA BRUTA ($)", "DESCUENTOS ($)", "VENTA NETA ($)", "GANANCIA ($)", "MARGEN %",
                "STK CIERRE", "VAL CIERRE COSTO ($)", "VAL CIERRE VENTA ($)", "ROTACION", "ESTADO", "ABC"
            ])
            for i in items_reporte:
                w.writerow([
                    i['sku'], i['descripcion'], i['categoria'], i['marca'], i['proveedor'],
                    i['stock_inicio'], f"{i['val_inicio_costo']:.2f}".replace('.', ','),
                    i['comp_cant'], f"{i['comp_total']:.2f}".replace('.', ','),
                    i['vent_cant'], f"{i['vent_bruta']:.2f}".replace('.', ','),
                    f"{i['vent_descuento']:.2f}".replace('.', ','), f"{i['vent_total']:.2f}".replace('.', ','),
                    f"{i['ganancia']:.2f}".replace('.', ','), f"{i['margen_pct']:.1f}%",
                    i['stock_cierre'], f"{i['val_cierre_costo']:.2f}".replace('.', ','),
                    f"{i['val_cierre_venta']:.2f}".replace('.', ','),
                    f"{i['rotacion']:.2f}".replace('.', ','), i['estado_label'], i['clase_abc']
                ])
            return descargar_archivo(io.BytesIO(csv_buf.getvalue().encode('utf-8-sig')), f"Stock_Integral_{desde_str}_al_{hasta_str}.csv", "text/csv; charset=utf-8")

    # -------------------------------------------------------------
    # 11. LISTAS NORMALIZADAS PARA SELECTS (GARANTIZA TEXTO VISIBLE)
    # -------------------------------------------------------------
    #sucursales_raw = Sucursal.query.all() if 'Sucursal' in globals() else []
    #sucursales = sorted([{'id': s.id, 'nombre': resolver_nombre_persona(s, 'Sucursal')} for s in sucursales_raw], key=lambda x: x['nombre'].lower())
    sucursales_raw = Sucursal.query.all() if 'Sucursal' in globals() else []
    sucursales = sorted(
        [{'id': s.id, 'nombre': texto_attr(s, ['nombre', 'sucursal', 'descripcion'], f"Sucursal #{s.id}")} for s in sucursales_raw],
        key=lambda x: x['nombre'].lower()
    )
    
    proveedores_raw = Proveedor.query.all() if Proveedor is not None else []
    proveedores = sorted([{'id': p.id, 'nombre': resolver_nombre_persona(p, 'Proveedor')} for p in proveedores_raw], key=lambda x: x['nombre'].lower())

    clientes_raw = Cliente.query.all() if 'Cliente' in globals() else []
    clientes = sorted([{'id': c.id, 'nombre': resolver_nombre_persona(c, 'Cliente')} for c in clientes_raw], key=lambda x: x['nombre'].lower())

    return render_template(
        'admin/reporte_stock_integral.html',
        items=items_reporte,
        totales=totales,
        graficas=graficas_data,
        desde=desde_str,
        hasta=hasta_str,
        dias_periodo=dias_periodo,
        sucursal_id=f_sucursal,
        proveedor_id=f_proveedor,
        cliente_id=f_cliente,
        categoria_sel=f_categoria,
        marca_sel=f_marca,
        estado_stock_sel=f_estado_stock,
        actividad_sel=f_actividad,
        clase_abc_sel=f_abc,
        q=request.args.get('q', ''),
        orden_sel=f_orden,
        sucursales=sucursales,
        clientes=clientes,
        proveedores=proveedores,
        categorias=sorted(categorias_set),
        marcas=sorted(marcas_set)
    )
    
      
    
@admin_bp.route('/manual-usuario')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def manual_usuario():
    hoy = get_argentina_time()
    return render_template('admin/manual_usuario.html', hoy=hoy)


@admin_bp.route('/manual-usuario/imprimir')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def manual_usuario_imprimir():
    hoy = get_argentina_time()
    return render_template('print/manual_usuario_print.html', hoy=hoy)





def _obtener_datos_reporte_diario(fecha_str=None, horizonte_dias=7, f_sucursal=None):
    ahora = get_argentina_time()
    if not fecha_str:
        fecha_str = ahora.strftime('%Y-%m-%d')
    if horizonte_dias not in (1, 3, 7, 15, 30):
        horizonte_dias = 7

    try:
        fecha_ref = datetime.strptime(fecha_str, '%Y-%m-%d').date()
    except Exception:
        fecha_ref = ahora.date()
        fecha_str = fecha_ref.strftime('%Y-%m-%d')

    if current_user.rol in ['admin', 'vendedor']:
        f_sucursal = current_user.sucursal_id

    inicio_dia = datetime.combine(fecha_ref, datetime.min.time())
    fin_dia = datetime.combine(fecha_ref, datetime.max.time())
    fecha_limite = fecha_ref + timedelta(days=horizonte_dias)

    sucursales = Sucursal.query.filter_by(activo=True).order_by(Sucursal.nombre).all()
    sucursal_obj = Sucursal.query.get(f_sucursal) if f_sucursal else None
    sucursal_nombre = sucursal_obj.nombre if sucursal_obj else 'Consolidado Global (Todas las Sucursales)'

    # 1. VENTAS Y DEVOLUCIONES DEL DÍA
    q_ventas_hoy = Venta.query.options(
        joinedload(Venta.cliente),
        joinedload(Venta.usuario),
        joinedload(Venta.sucursal)
    ).filter(Venta.fecha.between(inicio_dia, fin_dia))
    if f_sucursal:
        q_ventas_hoy = q_ventas_hoy.filter(Venta.sucursal_id == f_sucursal)
    ventas_hoy = q_ventas_hoy.order_by(Venta.fecha.desc()).all()

    ventas_hoy_bruto = sum(float(v.total or 0.0) for v in ventas_hoy)

    q_dev_caja_hoy = MovimientoFinanciero.query.filter(
        MovimientoFinanciero.fecha.between(inicio_dia, fin_dia),
        or_(
            MovimientoFinanciero.metodo_detalle == 'DEVOLUCION',
            MovimientoFinanciero.motivo.ilike('%Devolución%'),
            MovimientoFinanciero.motivo.ilike('%Devolucion%')
        )
    )
    if f_sucursal:
        q_dev_caja_hoy = q_dev_caja_hoy.join(Caja).filter(Caja.sucursal_id == f_sucursal)
    devs_caja_hoy = sum(float(m.monto or 0.0) for m in q_dev_caja_hoy.all())

    q_dev_cta_hoy = MovimientoCtaCte.query.filter(
        MovimientoCtaCte.fecha.between(inicio_dia, fin_dia),
        MovimientoCtaCte.tipo == 'DEVOLUCION'
    )
    if f_sucursal:
        q_dev_cta_hoy = q_dev_cta_hoy.filter(MovimientoCtaCte.sucursal_id == f_sucursal)
    devs_cta_hoy = sum(abs(float(m.monto or 0.0)) for m in q_dev_cta_hoy.all())

    devs_hoy_total = round(devs_caja_hoy + devs_cta_hoy, 2)
    ventas_hoy_neto = round(ventas_hoy_bruto - devs_hoy_total, 2)

    # 2. CAJAS Y TESORERÍA DEL DÍA
    ingresos_hoy = 0.0
    egresos_hoy = 0.0
    saldo_cajas_fisicas = 0.0
    saldo_cajas_virtuales = 0.0
    cajas_resumen = []

    if current_user.rol in ['admin', 'superadmin']:
        q_cajas = Caja.query
        if hasattr(Caja, 'activo'):
            q_cajas = q_cajas.filter(or_(Caja.activo == True, Caja.activo.is_(None)))
        if f_sucursal:
            q_cajas = q_cajas.filter(
                or_(Caja.sucursal_id == f_sucursal, Caja.tipo == 'VIRTUAL', Caja.sucursal_id.is_(None))
            )
        cajas_lista = q_cajas.order_by(Caja.tipo, Caja.nombre).all()
        caja_ids = [c.id for c in cajas_lista]

        for c in cajas_lista:
            if (c.tipo or '').upper() == 'FISICA':
                saldo_cajas_fisicas += float(c.saldo_actual or 0.0)
            else:
                saldo_cajas_virtuales += float(c.saldo_actual or 0.0)
            cajas_resumen.append(c)

        if caja_ids:
            movs_hoy = MovimientoFinanciero.query.filter(
                MovimientoFinanciero.caja_id.in_(caja_ids),
                MovimientoFinanciero.fecha.between(inicio_dia, fin_dia),
                or_(MovimientoFinanciero.es_transferencia == False, MovimientoFinanciero.es_transferencia.is_(None))
            ).all()
            ingresos_hoy = sum(float(m.monto or 0.0) for m in movs_hoy if m.tipo == 'INGRESO')
            egresos_hoy = sum(float(m.monto or 0.0) for m in movs_hoy if m.tipo == 'EGRESO')

    # 3. AGENDA DE CHEQUES EN CARTERA
    q_cheques = Cheque.query.filter(
        Cheque.estado == 'EN_CARTERA',
        Cheque.fecha_vencimiento <= fecha_limite
    )
    if f_sucursal:
        q_cheques = q_cheques.outerjoin(Venta, Cheque.venta_id == Venta.id).filter(
            or_(Venta.sucursal_id == f_sucursal, Cheque.venta_id.is_(None))
        )
    cheques_alerta_raw = q_cheques.order_by(Cheque.fecha_vencimiento.asc()).all()

    clientes_map = {c.id: c.razon_social for c in Cliente.query.all()}
    cheques_alerta = []
    total_cheques_hoy = 0.0
    total_cheques_vencidos = 0.0
    total_cheques_proximos = 0.0

    for ch in cheques_alerta_raw:
        if not ch.fecha_vencimiento:
            continue
        dias_diff = (ch.fecha_vencimiento - fecha_ref).days
        monto_ch = float(ch.monto or 0.0)
        if dias_diff < 0:
            prioridad = f'VENCIDO ({abs(dias_diff)}d)'
            badge = 'danger'
            total_cheques_vencidos += monto_ch
        elif dias_diff == 0:
            prioridad = 'VENCE HOY'
            badge = 'warning'
            total_cheques_hoy += monto_ch
        else:
            prioridad = f'EN {dias_diff} DÍAS'
            badge = 'info'
            total_cheques_proximos += monto_ch

        cheques_alerta.append({
            'cheque': ch,
            'cliente_nombre': clientes_map.get(ch.cliente_id, ch.emisor or 'Tercero'),
            'dias_diff': dias_diff,
            'prioridad': prioridad,
            'badge': badge
        })

    cheques_rechazados = Cheque.query.filter_by(estado='RECHAZADO').order_by(Cheque.fecha_vencimiento.desc()).limit(10).all()

    # 4. COBRANZAS URGENTES CLIENTES (CON DEVOLUCIONES DESCONTADAS)
    q_v_pend = Venta.query.options(joinedload(Venta.cliente)).filter(
        or_(Venta.esta_pagada == False, Venta.esta_pagada.is_(None))
    )
    if f_sucursal:
        q_v_pend = q_v_pend.filter(Venta.sucursal_id == f_sucursal)

    devs_rows = db.session.query(
        MovimientoCtaCte.venta_id,
        func.sum(func.abs(MovimientoCtaCte.monto))
    ).filter(
        MovimientoCtaCte.venta_id.isnot(None),
        or_(
            MovimientoCtaCte.tipo == 'DEVOLUCION',
            MovimientoCtaCte.descripcion.ilike('%Devolución%'),
            MovimientoCtaCte.descripcion.ilike('%Devolucion%')
        )
    ).group_by(MovimientoCtaCte.venta_id).all()
    devs_por_venta = {vid: float(m or 0.0) for vid, m in devs_rows}

    q_saldos_cli = db.session.query(
        MovimientoCtaCte.cliente_id,
        func.sum(MovimientoCtaCte.monto)
    )
    if f_sucursal:
        q_saldos_cli = q_saldos_cli.filter(MovimientoCtaCte.sucursal_id == f_sucursal)
    saldos_cli_map = {
        cid: round(float(m or 0.0), 2)
        for cid, m in q_saldos_cli.group_by(MovimientoCtaCte.cliente_id).all()
    }

    cobros_alerta = []
    total_cobros_vencidos = 0.0
    total_cobros_proximos = 0.0

    for v in q_v_pend.all():
        tot = float(v.total or 0.0)
        pag = float(v.total_pagado or 0.0)
        dev = float(devs_por_venta.get(v.id, 0.0) or 0.0)
        saldo = round(tot - pag - dev, 2)
        if saldo <= 0.01:
            continue
        if v.cliente_id and saldos_cli_map.get(v.cliente_id, 0.0) <= 0.01:
            continue
        if not v.fecha:
            continue

        fecha_v = v.fecha.date() if hasattr(v.fecha, 'date') else v.fecha
        plazo_dias = int(getattr(v, 'plazo_pago', 0) or 30)
        if plazo_dias <= 0:
            plazo_dias = 30
        fecha_vto = fecha_v + timedelta(days=plazo_dias)
        dias_para_vencer = (fecha_vto - fecha_ref).days

        if dias_para_vencer <= horizonte_dias:
            if dias_para_vencer < 0:
                total_cobros_vencidos += saldo
            else:
                total_cobros_proximos += saldo

            cobros_alerta.append({
                'venta': v,
                'cliente': v.cliente,
                'nombre_cliente': v.cliente.razon_social if v.cliente else 'Consumidor Final',
                'fecha_vto': fecha_vto,
                'dias_para_vencer': dias_para_vencer,
                'saldo': saldo
            })

    cobros_alerta.sort(key=lambda x: (x['dias_para_vencer'], -x['saldo']))

    # 5. VENCIMIENTOS CON PROVEEDORES
    prov_alerta = []
    total_prov_vencido = 0.0
    total_prov_proximo = 0.0

    if current_user.rol in ['admin', 'superadmin']:
        q_compras = Compra.query.options(joinedload(Compra.proveedor)).filter(
            Compra.total > Compra.total_pagado
        )
        if f_sucursal:
            q_compras = q_compras.join(
                MovimientoCtaCteProveedor,
                Compra.id == MovimientoCtaCteProveedor.compra_id
            ).filter(MovimientoCtaCteProveedor.sucursal_id == f_sucursal)

        for c in q_compras.all():
            saldo_c = round(float(getattr(c, 'saldo_pendiente', (c.total or 0) - (c.total_pagado or 0)) or 0.0), 2)
            if saldo_c <= 0.01:
                continue
            vto_c = c.fecha_vencimiento
            if not vto_c:
                continue
            dias_diff_c = (vto_c - fecha_ref).days
            if dias_diff_c <= horizonte_dias:
                if dias_diff_c < 0:
                    total_prov_vencido += saldo_c
                else:
                    total_prov_proximo += saldo_c
                prov_alerta.append({
                    'compra': c,
                    'proveedor': c.proveedor,
                    'vencimiento': vto_c,
                    'dias_diff': dias_diff_c,
                    'saldo': saldo_c
                })
        prov_alerta.sort(key=lambda x: (x['dias_diff'], -x['saldo']))

    # 6. ALERTAS DE STOCK
    q_reps = Repuesto.query.options(
        joinedload(Repuesto.sucursal),
        joinedload(Repuesto.proveedor)
    )
    if f_sucursal:
        q_reps = q_reps.filter(Repuesto.sucursal_id == f_sucursal)

    stock_alertas = []
    cant_sin_stock = 0
    cant_critico = 0

    for r in q_reps.all():
        stk = int(r.stock or 0)
        stk_min = int(getattr(r, 'stock_minimo', None) or getattr(r, 'minimo', None) or 0)
        if stk <= 0:
            cant_sin_stock += 1
            stock_alertas.append({
                'repuesto': r,
                'stock': stk,
                'stock_min': stk_min,
                'estado': 'SIN STOCK',
                'badge': 'danger'
            })
        elif stk_min > 0 and stk <= stk_min:
            cant_critico += 1
            stock_alertas.append({
                'repuesto': r,
                'stock': stk,
                'stock_min': stk_min,
                'estado': 'CRÍTICO',
                'badge': 'warning'
            })

    stock_alertas.sort(key=lambda x: (0 if x['stock'] <= 0 else 1, x['stock'], x['repuesto'].nombre or ''))

    # 7. PRESUPUESTOS PENDIENTES
    q_presos = Presupuesto.query.options(
        joinedload(Presupuesto.cliente),
        joinedload(Presupuesto.usuario)
    ).filter(Presupuesto.estado == 'PENDIENTE')
    if f_sucursal:
        q_presos = q_presos.filter(Presupuesto.sucursal_id == f_sucursal)

    presupuestos_pendientes = []
    for p in q_presos.order_by(Presupuesto.fecha.asc()).all():
        fecha_p = p.fecha.date() if (p.fecha and hasattr(p.fecha, 'date')) else fecha_ref
        antiguedad = (fecha_ref - fecha_p).days
        presupuestos_pendientes.append({
            'presupuesto': p,
            'antiguedad_dias': antiguedad,
            'por_vencer': antiguedad >= 5
        })

    resumen = {
        'ventas_hoy_cant': len(ventas_hoy),
        'ventas_hoy_bruto': round(ventas_hoy_bruto, 2),
        'devs_hoy_total': devs_hoy_total,
        'ventas_hoy_neto': ventas_hoy_neto,
        'ingresos_hoy': round(ingresos_hoy, 2),
        'egresos_hoy': round(egresos_hoy, 2),
        'balance_hoy': round(ingresos_hoy - egresos_hoy, 2),
        'saldo_cajas_fisicas': round(saldo_cajas_fisicas, 2),
        'saldo_cajas_virtuales': round(saldo_cajas_virtuales, 2),
        'cheques_cant': len(cheques_alerta),
        'total_cheques_alerta': round(total_cheques_vencidos + total_cheques_hoy + total_cheques_proximos, 2),
        'total_cheques_hoy_vencidos': round(total_cheques_vencidos + total_cheques_hoy, 2),
        'cobros_cant': len(cobros_alerta),
        'total_cobros_alerta': round(total_cobros_vencidos + total_cobros_proximos, 2),
        'total_cobros_vencidos': round(total_cobros_vencidos, 2),
        'prov_cant': len(prov_alerta),
        'total_prov_alerta': round(total_prov_vencido + total_prov_proximo, 2),
        'cant_sin_stock': cant_sin_stock,
        'cant_critico': cant_critico,
        'stock_alertas_total': len(stock_alertas),
        'presos_cant': len(presupuestos_pendientes),
        'total_presos': round(sum(float(x['presupuesto'].total or 0.0) for x in presupuestos_pendientes), 2)
    }

    return {
        'ahora': ahora,
        'fecha_str': fecha_str,
        'fecha_ref': fecha_ref,
        'horizonte_dias': horizonte_dias,
        'f_sucursal': f_sucursal,
        'sucursal_nombre': sucursal_nombre,
        'sucursales': sucursales,
        'resumen': resumen,
        'ventas_hoy': ventas_hoy,
        'cajas_resumen': cajas_resumen,
        'cheques_alerta': cheques_alerta,
        'cheques_rechazados': cheques_rechazados,
        'cobros_alerta': cobros_alerta,
        'prov_alerta': prov_alerta,
        'stock_alertas': stock_alertas,
        'presupuestos_pendientes': presupuestos_pendientes
    }


@admin_bp.route('/reportes/diario')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def reporte_diario():
    try:
        datos = _obtener_datos_reporte_diario(
            fecha_str=request.args.get('fecha'),
            horizonte_dias=request.args.get('dias', 7, type=int),
            f_sucursal=request.args.get('sucursal_id', type=int)
        )
        datos['stock_alertas'] = datos['stock_alertas'][:150]
        return render_template('admin/reporte_diario.html', **datos)
    except Exception as e:
        import traceback
        print("ERROR EN REPORTE DIARIO:", traceback.format_exc())
        flash(f"Error al generar el reporte diario: {str(e)}", "danger")
        return redirect(url_for('inventory.index'))


@admin_bp.route('/reportes/diario/imprimir')
@login_required
@roles_required('admin', 'superadmin', 'vendedor')
def reporte_diario_imprimir():
    try:
        datos = _obtener_datos_reporte_diario(
            fecha_str=request.args.get('fecha'),
            horizonte_dias=request.args.get('dias', 7, type=int),
            f_sucursal=request.args.get('sucursal_id', type=int)
        )
        return render_template('print/reporte_diario_print.html', **datos)
    except Exception as e:
        import traceback
        print("ERROR AL IMPRIMIR REPORTE DIARIO:", traceback.format_exc())
        flash(f"Error al preparar la impresión del parte diario: {str(e)}", "danger")
        return redirect(url_for('admin.reporte_diario'))