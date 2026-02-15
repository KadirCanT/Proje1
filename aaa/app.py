from flask import Flask, render_template, request, redirect, url_for, Response, jsonify
from markupsafe import Markup
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import mysql.connector
import datetime
import io
import warnings
import json

warnings.filterwarnings("ignore", category=UserWarning, module="pandas")

app = Flask(__name__)

DB_CONFIG = {
    "host": "localhost",
    "user": "root",
    "password": "root",
    "database": "sakila"
}

PASTEL = ["#00FF80", "#7700FF", "#FF0000", "#00FFEA", "#51FF00", "#E5FF00"]

def get_connection():
    return mysql.connector.connect(**DB_CONFIG)

def init_db():
    """Veritabanı tablosunu oluştur veya güncelle"""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        
        # Tablo yoksa oluştur
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reports (
                id INT AUTO_INCREMENT PRIMARY KEY,
                category VARCHAR(255) NOT NULL,
                sub_category VARCHAR(255),
                name VARCHAR(255) NOT NULL,
                query TEXT NOT NULL,
                description TEXT,
                is_active BOOLEAN DEFAULT TRUE,
                sort_order INT DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
            )
        """)
        
        # Mevcut kolonları kontrol et ve ekle
        cursor.execute("SHOW COLUMNS FROM reports")
        existing_columns = [col[0] for col in cursor.fetchall()]
        
        if 'description' not in existing_columns:
            cursor.execute("ALTER TABLE reports ADD COLUMN description TEXT")
            
        if 'is_active' not in existing_columns:
            cursor.execute("ALTER TABLE reports ADD COLUMN is_active BOOLEAN DEFAULT TRUE")
            
        if 'sort_order' not in existing_columns:
            cursor.execute("ALTER TABLE reports ADD COLUMN sort_order INT DEFAULT 0")
            
        if 'created_at' not in existing_columns:
            cursor.execute("ALTER TABLE reports ADD COLUMN created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP")
            
        if 'updated_at' not in existing_columns:
            cursor.execute("ALTER TABLE reports ADD COLUMN updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP")
        
        conn.commit()
    except Exception as e:
        print(f"DB Init Error: {e}")
    finally:
        conn.close()

def get_all_reports():
    conn = get_connection()
    try:
        df = pd.read_sql("SELECT * FROM reports ORDER BY sort_order, category, sub_category, id", conn)
        # Eksik kolonları varsayılan değerlerle doldur
        if 'is_active' not in df.columns:
            df['is_active'] = True
        if 'description' not in df.columns:
            df['description'] = ''
        if 'sort_order' not in df.columns:
            df['sort_order'] = 0
    finally:
        conn.close()
    return df.to_dict(orient="records")

# --- ADMIN ROTALARI ---

@app.route("/admin")
def admin():
    reports = get_all_reports()
    # Kategorileri benzersiz olarak çek (Filtreleme için)
    categories = sorted(list(set([r['category'] for r in reports if r['category']])))
    return render_template("admin.html", reports=reports, categories=categories)

@app.route("/add_report", methods=["POST"])
def add_report():
    category = request.form.get("category")
    sub_category = request.form.get("sub_category")
    name = request.form.get("name")
    query = request.form.get("query")
    description = request.form.get("description", "")
    
    conn = get_connection()
    try:
        cursor = conn.cursor()
        
        # description kolonu var mı kontrol et
        cursor.execute("SHOW COLUMNS FROM reports LIKE 'description'")
        has_description = cursor.fetchone()
        
        if has_description:
            cursor.execute(
                "INSERT INTO reports (category, sub_category, name, query, description, is_active) VALUES (%s, %s, %s, %s, %s, %s)",
                (category, sub_category, name, query, description, True)
            )
        else:
            cursor.execute(
                "INSERT INTO reports (category, sub_category, name, query) VALUES (%s, %s, %s, %s)",
                (category, sub_category, name, query)
            )
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for('admin'))

@app.route("/delete_report/<int:report_id>", methods=["POST"])
def delete_report(report_id):
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM reports WHERE id = %s", (report_id,))
        conn.commit()
    finally:
        conn.close()
    return redirect(url_for('admin'))

# --- RAPOR GÖRÜNTÜLEME VE DÜZENLEME ---

@app.route("/report/<int:report_id>", methods=["GET", "POST"])
def show_report(report_id):
    conn = get_connection()
    # Raporu çek
    df_report = pd.read_sql("SELECT * FROM reports WHERE id = %s", conn, params=(report_id,))
    if df_report.empty:
        conn.close()
        return "Rapor bulunamadı", 404
    report = df_report.iloc[0].to_dict()

    # Düzenleme İşlemi (Hem index'ten hem admin modal'dan gelen POST buraya düşer)
    if request.method == "POST":
        new_query = request.form.get("query")
        new_name = request.form.get("new_name") or report['name'] # Admin modalından gelirse
        run_only = request.form.get("run_only") == "true"  # Sadece çalıştır, kaydetme
        
        if run_only:
            # Sadece çalıştır, kaydetme - geçici SQL kullan
            query = new_query
        else:
            # Normal kaydetme işlemi
            cursor = conn.cursor()
            cursor.execute("UPDATE reports SET query=%s, name=%s WHERE id=%s", (new_query, new_name, report_id))
            conn.commit()
            conn.close()
            # Eğer admin panelinden düzenlendiyse oraya dön, değilse rapora dön
            referrer = request.referrer or ""
            if "/admin" in referrer:
                return redirect(url_for('admin'))
            return redirect(url_for('show_report', report_id=report_id))

    # --- Filtreleme ve Sorgu Çalıştırma Mantığı (Öncekiyle Aynı) ---
    # Varsayılan olarak veritabanındaki sorguyu kullan
    query = report.get("query", "")
    
    # Eğer POST ile run_only=true geldiyse, yeni query'yi kullan
    if request.method == "POST" and request.form.get("run_only") == "true":
        query = request.form.get("query", query)
    start_date = request.args.get("start_date") or (datetime.date.today() - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    end_date = request.args.get("end_date") or datetime.date.today().strftime("%Y-%m-%d")
    date = request.args.get("date") or datetime.date.today().strftime("%Y-%m-%d")
    kurum_kodu = request.args.get("kurum_kodu", "")
    export_csv = request.args.get("export")

    has_range = "{{start_date}}" in query and "{{end_date}}" in query
    has_single = "{{date}}" in query and not has_range
    has_kurum = "{{kurum_kodu}}" in query

    query_runtime = query.replace("{{start_date}}", f"'{start_date}'") \
                         .replace("{{end_date}}", f"'{end_date}'") \
                         .replace("{{date}}", f"'{date}'")
    if has_kurum:
        query_runtime = query_runtime.replace("{{kurum_kodu}}", f"'{kurum_kodu}'" if kurum_kodu else "''")

    kurumlar = []
    if has_kurum:
        try:
            kurumlar = pd.read_sql("SELECT DISTINCT kurum_kodu, kurum_adi FROM kurumlar ORDER BY kurum_adi", conn).to_dict(orient="records")
        except: pass

    chart_html, table_html = None, None
    try:
        df = pd.read_sql(query_runtime, conn)
        if export_csv == "csv" and not df.empty:
            conn.close()
            stream = io.StringIO()
            df.to_csv(stream, index=False)
            return Response(stream.getvalue(), mimetype="text/csv", headers={"Content-Disposition": f"attachment;filename=report_{report_id}.csv"})

        if not df.empty:
            for col in df.columns[1:]:
                df[col] = pd.to_numeric(df[col], errors='coerce').fillna(0)
            
            x_col = df.columns[0]
            y_cols = df.columns[1:]
            global_max = df[y_cols].max().max()
            
            fig = make_subplots(specs=[[{"secondary_y": True}]])
            for col in y_cols:
                user_choice = request.args.get(f"type_{col}", "line")
                is_secondary = df[col].max() < (global_max * 0.1) if global_max > 0 else False
                
                if user_choice == "bar":
                    fig.add_trace(go.Bar(x=df[x_col], y=df[col], name=col + (" (S)" if is_secondary else "")), secondary_y=is_secondary)
                elif user_choice == "area":
                    fig.add_trace(go.Scatter(x=df[x_col], y=df[col], mode="lines", fill="tozeroy", name=col + (" (S)" if is_secondary else "")), secondary_y=is_secondary)
                elif user_choice == "scatter":
                    fig.add_trace(go.Scatter(x=df[x_col], y=df[col], mode="markers", name=col + (" (S)" if is_secondary else ""), marker=dict(size=8)), secondary_y=is_secondary)
                elif user_choice == "pie":
                    # Pie grafikler için özel durum - x eksenindeki değerler etiket, y değerleri değer olur
                    fig.add_trace(go.Pie(labels=df[x_col], values=df[col], name=col, textinfo="label+percent", insidetextorientation="radial"))
                else:  # line (default)
                    fig.add_trace(go.Scatter(x=df[x_col], y=df[col], mode="lines+markers", name=col + (" (S)" if is_secondary else "")), secondary_y=is_secondary)

            fig.update_layout(template="plotly_white", height=500, colorway=PASTEL, hovermode="x unified", legend=dict(orientation="h", y=-0.2))
            chart_html = Markup(fig.to_html(full_html=False, config={'responsive': True}))
            table_html = Markup(df.to_html(classes="result-table table table-hover", index=False))
        else:
            chart_html = "<p class='alert alert-warning text-center'>Veri bulunamadı.</p>"
    except Exception as e:
        chart_html = f"<p class='alert alert-danger'>Hata: {e}</p>"
    finally:
        conn.close()

    reports_all = get_all_reports()
    category_tree = {}
    for r in reports_all:
        category_tree.setdefault(r["category"], {}).setdefault(r["sub_category"], []).append(r)

    return render_template(
        "index.html", category_tree=category_tree, chart=chart_html, table=table_html,
        query=query, query_runtime=query_runtime, current_report=report, start_date=start_date, end_date=end_date,
        date=date, has_range=has_range, has_single=has_single, has_kurum=has_kurum,
        kurumlar=kurumlar, kurum_kodu=kurum_kodu
    )

@app.route("/")
def index():
    reports = get_all_reports()
    category_tree = {}
    for r in reports:
        cat = r.get("category") or "Diğer"
        sub = r.get("sub_category") or "Genel"
        category_tree.setdefault(cat, {}).setdefault(sub, []).append(r)
    return render_template("index.html", category_tree=category_tree, current_report=None)

# --- EXPORT ROUTELARI ---

@app.route("/export/<int:report_id>/<format>")
def export_report(report_id, format):
    """Excel veya PDF formatında rapor dışa aktar"""
    conn = get_connection()
    
    # Raporu al
    df_report = pd.read_sql("SELECT * FROM reports WHERE id = %s", conn, params=(report_id,))
    if df_report.empty:
        conn.close()
        return "Rapor bulunamadı", 404
    
    report = df_report.iloc[0].to_dict()
    query = report.get("query", "")
    
    # Filtre parametrelerini al
    start_date = request.args.get("start_date") or (datetime.date.today() - datetime.timedelta(days=7)).strftime("%Y-%m-%d")
    end_date = request.args.get("end_date") or datetime.date.today().strftime("%Y-%m-%d")
    date = request.args.get("date") or datetime.date.today().strftime("%Y-%m-%d")
    kurum_kodu = request.args.get("kurum_kodu", "")
    
    has_range = "{{start_date}}" in query and "{{end_date}}" in query
    has_single = "{{date}}" in query and not has_range
    has_kurum = "{{kurum_kodu}}" in query
    
    query_runtime = query.replace("{{start_date}}", f"'{start_date}'") \
                         .replace("{{end_date}}", f"'{end_date}'") \
                         .replace("{{date}}", f"'{date}'")
    if has_kurum:
        query_runtime = query_runtime.replace("{{kurum_kodu}}", f"'{kurum_kodu}'" if kurum_kodu else "''")
    
    try:
        df = pd.read_sql(query_runtime, conn)
        if df.empty:
            return "Veri bulunamadı", 404
        
        if format == "excel":
            # Excel export
            output = io.BytesIO()
            with pd.ExcelWriter(output, engine='openpyxl') as writer:
                df.to_excel(writer, sheet_name='Rapor', index=False)
                
                # Excel formatını düzenle
                worksheet = writer.sheets['Rapor']
                for column in worksheet.columns:
                    max_length = 0
                    column_letter = column[0].column_letter
                    for cell in column:
                        try:
                            if len(str(cell.value)) > max_length:
                                max_length = len(str(cell.value))
                        except:
                            pass
                    adjusted_width = min(max_length + 2, 50)
                    worksheet.column_dimensions[column_letter].width = adjusted_width
            
            output.seek(0)
            return Response(
                output.getvalue(),
                mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                headers={"Content-Disposition": f"attachment;filename=report_{report_id}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"}
            )
            
        elif format == "pdf":
            # PDF export - basit tablo formatında
            output = io.BytesIO()
            
            from reportlab.lib import colors
            from reportlab.lib.pagesizes import letter, landscape
            from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
            from reportlab.lib.styles import getSampleStyleSheet
            
            doc = SimpleDocTemplate(output, pagesize=landscape(letter))
            elements = []
            
            styles = getSampleStyleSheet()
            title = Paragraph(f"<b>{report['name']}</b>", styles['Heading1'])
            elements.append(title)
            elements.append(Spacer(1, 12))
            
            # Tablo verilerini hazırla
            data = [df.columns.tolist()] + df.values.tolist()
            
            # Tablo oluştur
            table = Table(data)
            table.setStyle(TableStyle([
                ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0f766e')),
                ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
                ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
                ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
                ('FONTSIZE', (0, 0), (-1, 0), 10),
                ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
                ('BACKGROUND', (0, 1), (-1, -1), colors.beige),
                ('GRID', (0, 0), (-1, -1), 1, colors.black),
                ('FONTNAME', (0, 1), (-1, -1), 'Helvetica'),
                ('FONTSIZE', (0, 1), (-1, -1), 8),
                ('TOPPADDING', (0, 1), (-1, -1), 6),
                ('BOTTOMPADDING', (0, 1), (-1, -1), 6),
            ]))
            
            elements.append(table)
            doc.build(elements)
            
            output.seek(0)
            return Response(
                output.getvalue(),
                mimetype="application/pdf",
                headers={"Content-Disposition": f"attachment;filename=report_{report_id}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"}
            )
        else:
            return "Geçersiz format", 400
            
    except Exception as e:
        return f"Hata: {str(e)}", 500
    finally:
        conn.close()

@app.route("/api/favorites", methods=["GET", "POST"])
def favorites():
    """Favori raporları yönet (localStorage senkronizasyonu için)"""
    if request.method == "POST":
        # Client-side favorileri server'a kaydet
        data = request.get_json()
        # Burada session veya veritabanı kullanılabilir
        # Şimdilik sadece success dönelim, client-side localStorage kullanılacak
        return jsonify({"status": "success"})
    return jsonify({"favorites": []})

# --- ADMIN ENHANCEMENT ROUTELARI ---

@app.route("/admin/test_query", methods=["POST"])
def test_query():
    """SQL sorgusunu test et (kaydetmeden önce)"""
    data = request.get_json()
    query = data.get("query", "")
    
    if not query:
        return jsonify({"success": False, "error": "Sorgu boş olamaz"})
    
    conn = get_connection()
    try:
        # Sadece ilk 10 satırı getir (güvenlik için)
        test_query = query + " LIMIT 10" if "LIMIT" not in query.upper() else query
        df = pd.read_sql(test_query, conn)
        
        return jsonify({
            "success": True,
            "columns": df.columns.tolist(),
            "data": df.head(5).to_dict(orient="records"),
            "total_rows": len(df),
            "preview": df.to_html(classes="table table-sm table-striped", index=False, max_rows=5)
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})
    finally:
        conn.close()

@app.route("/admin/duplicate/<int:report_id>", methods=["POST"])
def duplicate_report(report_id):
    """Raporu kopyala (duplicate)"""
    conn = get_connection()
    try:
        # Orijinal raporu al
        df = pd.read_sql("SELECT * FROM reports WHERE id = %s", conn, params=(report_id,))
        if df.empty:
            return "Rapor bulunamadı", 404
        
        original = df.iloc[0].to_dict()
        
        cursor = conn.cursor()
        cursor.execute(
            """INSERT INTO reports (category, sub_category, name, query, description, is_active) 
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (
                original['category'],
                original['sub_category'],
                original['name'] + " (Kopya)",
                original['query'],
                original.get('description', ''),
                original.get('is_active', True)
            )
        )
        conn.commit()
    finally:
        conn.close()
    
    return redirect(url_for('admin'))

@app.route("/admin/bulk_delete", methods=["POST"])
def bulk_delete():
    """Toplu silme işlemi"""
    data = request.get_json()
    report_ids = data.get("ids", [])
    
    if not report_ids:
        return jsonify({"success": False, "error": "Silinecek rapor seçilmedi"})
    
    conn = get_connection()
    try:
        cursor = conn.cursor()
        # Güvenli parametre geçişi için
        format_strings = ','.join(['%s'] * len(report_ids))
        cursor.execute(f"DELETE FROM reports WHERE id IN ({format_strings})", tuple(report_ids))
        conn.commit()
        return jsonify({"success": True, "deleted_count": len(report_ids)})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})
    finally:
        conn.close()

@app.route("/admin/toggle_active/<int:report_id>", methods=["POST"])
def toggle_active(report_id):
    """Raporun aktif/pasif durumunu değiştir"""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        
        # Önce is_active kolonunun var olduğundan emin ol
        cursor.execute("SHOW COLUMNS FROM reports LIKE 'is_active'")
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE reports ADD COLUMN is_active BOOLEAN DEFAULT TRUE")
        
        # Mevcut durumu al
        cursor.execute("SELECT is_active FROM reports WHERE id = %s", (report_id,))
        result = cursor.fetchone()
        
        if not result:
            return jsonify({"success": False, "error": "Rapor bulunamadı"})
        
        current_status = result[0] if result[0] is not None else True
        new_status = not current_status
        
        cursor.execute(
            "UPDATE reports SET is_active = %s WHERE id = %s",
            (new_status, report_id)
        )
        conn.commit()
        
        return jsonify({
            "success": True, 
            "is_active": new_status,
            "message": "Rapor aktif" if new_status else "Rapor pasif"
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})
    finally:
        conn.close()

@app.route("/admin/update_full/<int:report_id>", methods=["POST"])
def update_report_full(report_id):
    """Raporun tüm alanlarını güncelle (kategori dahil)"""
    conn = get_connection()
    try:
        data = request.get_json()
        
        cursor = conn.cursor()
        cursor.execute("""
            UPDATE reports 
            SET category = %s, 
                sub_category = %s, 
                name = %s, 
                query = %s,
                description = %s,
                updated_at = NOW()
            WHERE id = %s
        """, (
            data.get('category'),
            data.get('sub_category'),
            data.get('name'),
            data.get('query'),
            data.get('description', ''),
            report_id
        ))
        conn.commit()
        
        return jsonify({"success": True, "message": "Rapor güncellendi"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})
    finally:
        conn.close()

@app.route("/admin/stats")
def admin_stats():
    """Admin paneli için istatistikler"""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        
        # Toplam rapor sayısı
        cursor.execute("SELECT COUNT(*) FROM reports")
        total = cursor.fetchone()[0]
        
        # Kategori dağılımı
        cursor.execute("""
            SELECT category, COUNT(*) as count 
            FROM reports 
            GROUP BY category 
            ORDER BY count DESC
        """)
        categories = [{"category": row[0], "count": row[1]} for row in cursor.fetchall()]
        
        # Son eklenen 5 rapor
        cursor.execute("""
            SELECT id, name, category, created_at 
            FROM reports 
            ORDER BY id DESC 
            LIMIT 5
        """)
        recent = []
        for row in cursor.fetchall():
            recent.append({
                "id": row[0],
                "name": row[1],
                "category": row[2],
                "created_at": str(row[3]) if row[3] else None
            })
        
        return jsonify({
            "total": total,
            "categories": categories,
            "recent": recent
        })
    except Exception as e:
        return jsonify({"error": str(e)})
    finally:
        conn.close()

@app.route("/admin/reorder", methods=["POST"])
def reorder_reports():
    """Rapor sıralamasını güncelle"""
    data = request.get_json()
    orders = data.get("orders", [])  # [{"id": 1, "sort_order": 0}, ...]
    
    conn = get_connection()
    try:
        cursor = conn.cursor()
        
        # sort_order kolonu var mı kontrol et
        cursor.execute("SHOW COLUMNS FROM reports LIKE 'sort_order'")
        if not cursor.fetchone():
            cursor.execute("ALTER TABLE reports ADD COLUMN sort_order INT DEFAULT 0")
        
        for item in orders:
            cursor.execute(
                "UPDATE reports SET sort_order = %s WHERE id = %s",
                (item['sort_order'], item['id'])
            )
        conn.commit()
        return jsonify({"success": True})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})
    finally:
        conn.close()

if __name__ == "__main__":
    init_db()  # Veritabanını başlat
    app.run(debug=True)