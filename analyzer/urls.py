from django.urls import path
from . import views

urlpatterns = [
    # Ana sayfa (üyeliksiz kodla hızlı şikayet + serbest kurum/URL + Şikayetvar akışı)
    path('', views.student_form, name='student_form'),
    path('api/send-feedback-code/', views.send_feedback_code, name='send_feedback_code'),
    path('gonderi/yeni/', views.create_open_member_feedback, name='create_open_member_feedback'),

    # Şikayetvar tarzı kuruma özel sayfa, üye gönderisi ve yorumlar
    path('kurum/<int:institution_id>/', views.institution_feed, name='institution_feed'),
    path('kurum/<int:institution_id>/gonderi/', views.create_member_feedback, name='create_member_feedback'),
    path('bildirim/<int:pk>/yorum/', views.add_comment, name='add_comment'),

    # Mavi tikli kurum üyeliği ve doğrulama
    path('kurum-uyelik/kayit/', views.institution_register, name='institution_register'),
    path('kurum-uyelik/dogrula/', views.institution_verify, name='institution_verify'),

    # E-posta doğrulamalı bireysel üye hesap sistemi (topluluk akışına özel)
    path('hesap/kayit/', views.member_register, name='member_register'),
    path('hesap/dogrula/', views.member_verify_email, name='member_verify_email'),
    path('hesap/giris/', views.member_login, name='member_login'),
    path('hesap/cikis/', views.member_logout, name='member_logout'),

    # Takip ve kurum yöneticisi paneli
    path('takip/', views.track_status, name='track_status'),
    path('dashboard/', views.dashboard, name='dashboard'),
    path('update-status/<int:pk>/', views.update_status, name='update_status'),
    path('toggle-privacy/<int:pk>/', views.toggle_feedback_privacy, name='toggle_feedback_privacy'),
    path('reanalyze/<int:pk>/', views.reanalyze_feedback, name='reanalyze_feedback'),
    path('export/', views.export_to_excel, name='export_to_excel'),
    path('api/analyze/', views.api_analyze, name='api_analyze'),
]
